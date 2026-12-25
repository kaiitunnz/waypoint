"""Unit tests for the claude_tty transcript normalizer."""

import json
from datetime import UTC, datetime
from typing import Any
from unittest.mock import ANY

import pytest

from claude_signatures import thinking_block
from waypoint.backends.claude_code.normalize import is_injected_user_turn
from waypoint.backends.claude_tty.normalize import (
    NormalizedEvent,
    TranscriptNormalizer,
    TypedPrompt,
    typed_prompt,
)
from waypoint.runtime import _assemble_agent_reply
from waypoint.schemas import EventKind, EventRecord, SessionStatus
from waypoint.telemetry.facts import TelemetryFilter, TelemetryRange
from waypoint.telemetry.nl import NLInsightRequest
from waypoint.telemetry.summarizer import _parse_reply, _parse_selections

# ── helpers ───────────────────────────────────────────────────────────────────


def _assistant_record(
    message_id: str,
    content: list[dict],
    stop_reason: str = "end_turn",
    usage: dict | None = None,
    model: str = "claude-opus-4-8",
) -> dict:
    return {
        "type": "assistant",
        "message": {
            "id": message_id,
            "content": content,
            "stop_reason": stop_reason,
            "usage": usage or {"input_tokens": 10, "output_tokens": 5},
            "model": model,
        },
    }


def _user_record(content: list[dict] | str) -> dict:
    return {"type": "user", "message": {"content": content}}


def _tool_use_block(tool_id: str, name: str, inp: dict) -> dict:
    return {"type": "tool_use", "id": tool_id, "name": name, "input": inp}


def _tool_result_block(tool_use_id: str, result: str, is_error: bool = False) -> dict:
    return {
        "type": "tool_result",
        "tool_use_id": tool_use_id,
        "content": result,
        "is_error": is_error,
    }


def _text_block(text: str) -> dict:
    return {"type": "text", "text": text}


@pytest.mark.parametrize("instance", [False, True])
def test_oneshot_uses_final_json_after_narration_and_tools(instance: bool) -> None:
    reply = (
        [{"template_id": "total_footprint", "evidence_ids": ["total_bytes"]}]
        if instance
        else {
            "prose": "- You used 32k tokens.",
            "evidence": [
                {"statement": "32k tokens", "metric": "tokens", "value": "32000"}
            ],
            "confidence": "medium",
        }
    )
    records = [
        _assistant_record(
            "narration",
            [_text_block("I'll inspect the rest of the payload.")],
            stop_reason="tool_use",
        ),
        _assistant_record(
            "tool",
            [_tool_use_block("read", "Bash", {"command": "tail payload.json"})],
            stop_reason="tool_use",
        ),
        _user_record([_tool_result_block("read", "payload data")]),
        _assistant_record("final", [_text_block(json.dumps(reply))]),
    ]
    norm = TranscriptNormalizer()
    now = datetime.now(UTC)
    events: list[EventRecord] = []
    for record in records:
        for event in norm.process_record(record):
            events.append(
                EventRecord(
                    session_id="s",
                    ts=now,
                    kind=event.kind,
                    text=event.text,
                    metadata=event.metadata,
                    sequence=len(events) + 1,
                )
            )
    raw = _assemble_agent_reply(events)
    assert json.loads(raw) == reply
    if instance:
        assert _parse_selections(raw) == reply
    else:
        request = NLInsightRequest(
            range=TelemetryRange(start=now, end=now, tz="UTC"),
            filters=TelemetryFilter(),
        )
        insight = _parse_reply(raw, request, backend="claude_code", model="haiku")
        assert insight is not None
        assert insight.prose == "- You used 32k tokens."
        assert insight.confidence == "medium"
        assert len(insight.evidence) == 1


def _edit_result_record(
    tool_use_id: str, tool_use_result: dict, is_error: bool = False
) -> dict:
    return {
        "type": "user",
        "message": {
            "content": [_tool_result_block(tool_use_id, "ok", is_error=is_error)]
        },
        "toolUseResult": tool_use_result,
    }


# ── _is_injected_turn ─────────────────────────────────────────────────────────


def test_is_injected_task_notification() -> None:
    assert is_injected_user_turn("<task-notification>foo</task-notification>")


def test_is_injected_task_notification_leading_whitespace() -> None:
    assert is_injected_user_turn("  \n<task-notification>bar</task-notification>")


def test_is_injected_context_summary() -> None:
    assert is_injected_user_turn(
        "This session is being continued from a previous conversation."
    )


def test_not_injected_plain_text() -> None:
    assert not is_injected_user_turn("Hello, world!")


def test_not_injected_list_content() -> None:
    assert not is_injected_user_turn([{"type": "tool_result", "content": "ok"}])


def test_not_injected_none() -> None:
    assert not is_injected_user_turn(None)


# ── TranscriptNormalizer: task notifications ───────────────────────────────────


def _task_notification_record(content: str, uuid: str = "rec-uuid") -> dict:
    return {
        "type": "user",
        "uuid": uuid,
        "origin": {"kind": "task-notification"},
        "message": {"content": content},
    }


def test_task_notification_emits_one_system_note() -> None:
    norm = TranscriptNormalizer()
    content = (
        "<task-notification><task-id>t1</task-id>"
        "<output-file>/tmp/tasks/t1.output</output-file><status>completed</status>"
        '<summary>Agent "Review" finished</summary><result>report</result>'
        "</task-notification>"
    )
    events = norm.process_record(_task_notification_record(content))
    assert len(events) == 1
    ev = events[0]
    assert ev.kind == EventKind.SYSTEM_NOTE
    assert ev.text == 'Agent "Review" finished'
    assert ev.status == SessionStatus.RUNNING
    assert ev.metadata["method"] == "task_notification"
    assert ev.metadata["item_type"] == "task_notification"
    payload = ev.metadata["task_notification"]
    assert payload["kind"] == "agent"
    assert payload["id"] == "rec-uuid"
    assert payload["status"] == "completed"
    # An agent's output-file is its transcript; the report rides inline.
    assert "capture_host_files" not in ev.metadata
    assert "capture_host_text" not in ev.metadata


def test_task_notification_monitor_event_has_no_capture() -> None:
    norm = TranscriptNormalizer()
    content = (
        "<task-notification><task-id>m1</task-id>"
        '<summary>Monitor event: "watch"</summary><event>FAIL</event>'
        "</task-notification>"
    )
    events = norm.process_record(_task_notification_record(content))
    assert len(events) == 1
    assert events[0].metadata["task_notification"]["kind"] == "monitor"
    assert "capture_host_files" not in events[0].metadata
    assert "capture_host_text" not in events[0].metadata


def test_contentless_task_notification_stays_suppressed() -> None:
    norm = TranscriptNormalizer()
    content = "<task-notification>ping</task-notification>"
    assert norm.process_record(_task_notification_record(content)) == []


def test_continuation_summary_still_suppressed() -> None:
    norm = TranscriptNormalizer()
    record = {
        "type": "user",
        "message": {"content": "This session is being continued from a previous..."},
    }
    assert norm.process_record(record) == []


_QUEUED_NOTIFICATION = (
    "<task-notification><task-id>q1</task-id>"
    '<summary>Agent "Queued" finished</summary><result>done</result>'
    "</task-notification>"
)


def _queue_op(content: str, operation: str = "enqueue") -> dict:
    return {"type": "queue-operation", "operation": operation, "content": content}


def test_queue_operation_enqueue_emits_one_system_note() -> None:
    norm = TranscriptNormalizer()
    events = norm.process_record(_queue_op(_QUEUED_NOTIFICATION))
    assert len(events) == 1
    ev = events[0]
    assert ev.kind == EventKind.SYSTEM_NOTE
    assert ev.text == 'Agent "Queued" finished'
    # Queued, not delivered: the note keeps the session's status.
    assert ev.status is None
    assert ev.metadata["method"] == "task_notification"


def test_queue_operation_remove_is_ignored() -> None:
    # ``remove`` echoes the same content but must not surface a second note.
    norm = TranscriptNormalizer()
    assert (
        norm.process_record(_queue_op(_QUEUED_NOTIFICATION, operation="remove")) == []
    )


def test_queue_operation_without_task_notification_is_dropped() -> None:
    norm = TranscriptNormalizer()
    assert norm.process_record(_queue_op("some other queued prompt")) == []


def test_enqueue_then_user_turn_of_same_notification_emits_once() -> None:
    # An idle-boundary session records the notification as both an enqueue and a
    # user turn; the note surfaces once and the delivery starts the turn.
    norm = TranscriptNormalizer()
    first = norm.process_record(_queue_op(_QUEUED_NOTIFICATION))
    second = norm.process_record(_task_notification_record(_QUEUED_NOTIFICATION))
    assert len(first) == 1
    assert [(ev.kind, ev.status) for ev in second] == [
        (EventKind.STATUS_UPDATE, SessionStatus.RUNNING)
    ]


def test_user_turn_then_enqueue_of_same_notification_emits_once() -> None:
    norm = TranscriptNormalizer()
    first = norm.process_record(_task_notification_record(_QUEUED_NOTIFICATION))
    second = norm.process_record(_queue_op(_QUEUED_NOTIFICATION))
    assert len(first) == 1
    assert second == []


def test_distinct_enqueued_notifications_each_emit() -> None:
    norm = TranscriptNormalizer()
    other = _QUEUED_NOTIFICATION.replace(
        "<result>done</result>", "<result>other</result>"
    )
    first = norm.process_record(_queue_op(_QUEUED_NOTIFICATION))
    second = norm.process_record(_queue_op(other))
    assert len(first) == 1
    assert len(second) == 1


# ── TranscriptNormalizer: subagent hand-backs ───────────────────────────────────

_HANDBACK_CONTENT = (
    '<agent-message from="agent-x">\n'
    "[Subagent hand-back] preamble text. The report follows:\n"
    "  Line one of the report.\n"
    "  Line two of the report.\n"
    "</agent-message>"
)
_AGENT_NOTIFICATION = (
    "<task-notification><task-id>agent-x</task-id><status>completed</status>"
    '<summary>Agent "X" finished</summary>'
    "<result>This agent's report was delivered as a message.</result>"
    "</task-notification>"
)
_EXPECTED_REPORT = "Line one of the report.\nLine two of the report."


def test_handback_attaches_to_matching_task_notification() -> None:
    norm = TranscriptNormalizer()
    # The hand-back itself surfaces nothing; it is buffered for the notification.
    assert norm.process_record(_queue_op(_HANDBACK_CONTENT)) == []
    events = norm.process_record(_task_notification_record(_AGENT_NOTIFICATION))
    assert len(events) == 1
    assert events[0].metadata["task_notification"]["result_preview"] == _EXPECTED_REPORT


def test_handback_via_user_turn_also_attaches() -> None:
    norm = TranscriptNormalizer()
    user_form = {
        "type": "user",
        "message": {
            "content": "Another Claude session sent a message:\n" + _HANDBACK_CONTENT
        },
    }
    [status] = norm.process_record(user_form)
    assert status.kind is EventKind.STATUS_UPDATE
    assert status.status is SessionStatus.RUNNING
    events = norm.process_record(_queue_op(_AGENT_NOTIFICATION))
    assert len(events) == 1
    assert events[0].metadata["task_notification"]["result_preview"] == _EXPECTED_REPORT


def test_task_notification_without_handback_keeps_its_own_result() -> None:
    norm = TranscriptNormalizer()
    events = norm.process_record(_task_notification_record(_AGENT_NOTIFICATION))
    assert len(events) == 1
    preview = events[0].metadata["task_notification"]["result_preview"]
    assert preview == "This agent's report was delivered as a message."


def test_orphan_handback_surfaces_nothing() -> None:
    norm = TranscriptNormalizer()
    assert norm.process_record(_queue_op(_HANDBACK_CONTENT)) == []


def test_notification_before_handback_keeps_placeholder() -> None:
    # Reverse of the real ordering (hand-back precedes the notification): the
    # report can't attach, so the placeholder result stands and a late hand-back
    # surfaces nothing on its own — graceful degradation, no mis-attach.
    norm = TranscriptNormalizer()
    events = norm.process_record(_task_notification_record(_AGENT_NOTIFICATION))
    assert len(events) == 1
    assert (
        events[0].metadata["task_notification"]["result_preview"]
        == "This agent's report was delivered as a message."
    )
    assert norm.process_record(_queue_op(_HANDBACK_CONTENT)) == []


# ── TranscriptNormalizer: peer messages ────────────────────────────────────────

_PEER_ELEMENT = (
    '<cross-session-message from="uds:/run/user/1000/cc-socks/42.sock" '
    'from-name="flowmesh-v2-38" from-mode="prompting">\n'
    "Review fixes pushed. Gate is green.\n"
    "</cross-session-message>"
)
_PEER_GUIDANCE = (
    "\n\nThis came from another Claude session — not typed by your user, but very "
    "likely working on their behalf."
)
_AGENT_ELEMENT = (
    '<agent-message from="a5481671">\nInterim: leg 18 is MIXED.\n</agent-message>'
)


def _peer_user_record(element: str) -> dict:
    return {
        "type": "user",
        "isMeta": True,
        "origin": {"kind": "peer", "from": "uds:/x.sock"},
        "message": {
            "content": "Another Claude session sent a message:\n"
            + element
            + _PEER_GUIDANCE
        },
    }


def _is_running_status(event: NormalizedEvent) -> bool:
    return (
        event.kind is EventKind.STATUS_UPDATE and event.status is SessionStatus.RUNNING
    )


def _message_card(event: NormalizedEvent) -> dict:
    assert event.kind is EventKind.SYSTEM_NOTE
    assert event.metadata["method"] == "task_notification"
    payload = event.metadata["task_notification"]
    assert payload["kind"] == "message"
    return payload


def test_idle_peer_user_record_emits_message_card_and_running() -> None:
    norm = TranscriptNormalizer()
    [event] = norm.process_record(_peer_user_record(_PEER_ELEMENT))
    assert event.status is SessionStatus.RUNNING
    payload = _message_card(event)
    assert payload["summary"] == "Message from flowmesh-v2-38"
    assert payload["result_preview"] == "Review fixes pushed. Gate is green."
    assert payload["status"] is None


def test_busy_peer_enqueue_then_remove_emits_once_without_status() -> None:
    norm = TranscriptNormalizer()
    [event] = norm.process_record(_queue_op(_PEER_ELEMENT))
    _message_card(event)
    assert event.status is None
    assert norm.process_record(_queue_op(_PEER_ELEMENT, operation="remove")) == []


def test_identical_peer_messages_each_surface() -> None:
    norm = TranscriptNormalizer()
    for _ in range(2):
        [event] = norm.process_record(_queue_op(_PEER_ELEMENT))
        _message_card(event)
    for _ in range(2):
        [status] = norm.process_record(_peer_user_record(_PEER_ELEMENT))
        assert _is_running_status(status)
    # A third delivery with no pending enqueue is a new message.
    [event] = norm.process_record(_peer_user_record(_PEER_ELEMENT))
    _message_card(event)


def test_agent_message_is_labeled_by_its_sender_id() -> None:
    norm = TranscriptNormalizer()
    [event] = norm.process_record(_peer_user_record(_AGENT_ELEMENT))
    assert event.status is SessionStatus.RUNNING
    payload = _message_card(event)
    assert payload["summary"] == "Message from a5481671"
    assert payload["result_preview"] == "Interim: leg 18 is MIXED."


def test_peer_origin_task_notification_keeps_task_path() -> None:
    norm = TranscriptNormalizer()
    record = {
        "type": "user",
        "origin": {"kind": "peer"},
        "message": {"content": _QUEUED_NOTIFICATION},
    }
    [event] = norm.process_record(record)
    assert event.metadata["task_notification"]["kind"] == "agent"


def test_quoted_peer_element_in_human_text_is_not_a_peer_message() -> None:
    norm = TranscriptNormalizer()
    quoting = "Why does this render oddly?\n" + _PEER_ELEMENT
    assert norm.process_record(_queue_op(quoting)) == []
    assert norm.process_record({"type": "user", "message": {"content": quoting}}) == []


def test_unparsable_peer_record_sets_running_without_a_card() -> None:
    norm = TranscriptNormalizer()
    record = {
        "type": "user",
        "origin": {"kind": "peer"},
        "message": {"content": "Another Claude session sent a message:\n<odd/>"},
    }
    [status] = norm.process_record(record)
    assert _is_running_status(status)


# ── TranscriptNormalizer: assistant records ────────────────────────────────────


def test_text_block_emits_agent_output() -> None:
    norm = TranscriptNormalizer()
    record = _assistant_record("msg1", [_text_block("Hello")])
    events = norm.process_record(record)
    # text block + synthesized result
    assert len(events) == 2
    text_ev = events[0]
    assert text_ev.kind == EventKind.AGENT_OUTPUT
    assert text_ev.text == "Hello"
    assert text_ev.status == SessionStatus.RUNNING
    assert text_ev.metadata["item_id"] == "msg1"


def test_tool_use_block_emits_tool_call() -> None:
    norm = TranscriptNormalizer()
    block = _tool_use_block("tu1", "Bash", {"command": "ls"})
    # stop_reason=tool_use → no synthesized result
    record = _assistant_record("msg1", [block], stop_reason="tool_use")
    events = norm.process_record(record)
    assert len(events) == 1
    ev = events[0]
    assert ev.kind == EventKind.TOOL_CALL
    assert "Bash" in ev.text
    assert ev.metadata["tool_use_id"] == "tu1"
    assert ev.metadata["tool_name"] == "Bash"
    assert ev.status == SessionStatus.RUNNING


def test_thinking_block_is_skipped() -> None:
    norm = TranscriptNormalizer()
    blocks = [
        {"type": "thinking", "thinking": "hmm"},
        _text_block("Answer"),
    ]
    record = _assistant_record("msg1", blocks)
    events = norm.process_record(record)
    kinds = [e.kind for e in events]
    assert EventKind.AGENT_OUTPUT in kinds
    assert all(e.kind != EventKind.TOOL_CALL for e in events)
    # no event emitted for thinking
    assert sum(1 for e in events if e.kind == EventKind.AGENT_OUTPUT) == 1


def test_result_synthesized_on_end_turn() -> None:
    norm = TranscriptNormalizer()
    record = _assistant_record("msg1", [_text_block("Done")], stop_reason="end_turn")
    events = norm.process_record(record)
    result_events = [e for e in events if e.metadata.get("method") == "result"]
    assert len(result_events) == 1
    result = result_events[0]
    assert result.kind == EventKind.SYSTEM_NOTE
    assert result.status == SessionStatus.IDLE
    assert result.metadata["stop_reason"] == "end_turn"


def test_no_result_when_stop_reason_is_tool_use() -> None:
    norm = TranscriptNormalizer()
    record = _assistant_record(
        "msg1", [_tool_use_block("tu1", "Read", {})], stop_reason="tool_use"
    )
    events = norm.process_record(record)
    assert not any(e.metadata.get("method") == "result" for e in events)


def test_no_result_when_tool_use_block_present_despite_end_turn() -> None:
    """A record with tool_use blocks must not synthesize a result regardless of stop_reason."""
    norm = TranscriptNormalizer()
    record = _assistant_record(
        "msg1",
        [_tool_use_block("tu1", "Read", {}), _text_block("ok")],
        stop_reason="end_turn",
    )
    events = norm.process_record(record)
    assert not any(e.metadata.get("method") == "result" for e in events)


def _synthetic_record(message_id: str, text: str) -> dict:
    # The exact shape the CLI writes for a fabricated (non-model) turn: model
    # "<synthetic>", stop_sequence, zero tokens. Phantom placeholders and real
    # interrupted partials are indistinguishable except by their text.
    return _assistant_record(
        message_id,
        [_text_block(text)],
        stop_reason="stop_sequence",
        usage={"input_tokens": 0, "output_tokens": 0},
        model="<synthetic>",
    )


def test_resume_noop_turn_suppresses_phantom_text() -> None:
    """A synthetic "No response requested." turn emits no agent_output.

    The CLI injects it after a `--resume` relaunch; it must not pollute the
    transcript, but the turn still resolves to idle.
    """
    norm = TranscriptNormalizer()
    events = norm.process_record(_synthetic_record("msg1", "No response requested."))
    assert not any(e.kind == EventKind.AGENT_OUTPUT for e in events)
    result_events = [e for e in events if e.metadata.get("method") == "result"]
    assert len(result_events) == 1
    assert result_events[0].status == SessionStatus.IDLE
    assert result_events[0].metadata["stop_reason"] == "stop_sequence"


def test_interrupted_partial_is_not_suppressed() -> None:
    """A synthetic turn is only the phantom when its text is the exact placeholder.

    Interrupted partials and API-error notices share the phantom's shape
    (synthetic model, stop_sequence, zero tokens); their real text must survive.
    """
    norm = TranscriptNormalizer()
    partial = norm.process_record(
        _synthetic_record("msg1", "Git-based review works fine")
    )
    assert [e.text for e in partial if e.kind == EventKind.AGENT_OUTPUT] == [
        "Git-based review works fine"
    ]

    error = norm.process_record(
        _synthetic_record("msg2", "Please run /login · API Error: 401")
    )
    assert [e.text for e in error if e.kind == EventKind.AGENT_OUTPUT] == [
        "Please run /login · API Error: 401"
    ]


def test_real_turn_with_placeholder_text_is_kept() -> None:
    """A real model turn is never suppressed, even at zero tokens or that text.

    Only the synthetic marker gates suppression, so a genuine model message
    survives regardless of token count or wording.
    """
    norm = TranscriptNormalizer()
    zero_token = _assistant_record(
        "msg1",
        [_text_block("Reached the boundary.")],
        stop_reason="stop_sequence",
        usage={"input_tokens": 20, "output_tokens": 0},
    )
    assert [
        e.text
        for e in norm.process_record(zero_token)
        if e.kind == EventKind.AGENT_OUTPUT
    ] == ["Reached the boundary."]

    quoting = _assistant_record(
        "msg2",
        [_text_block("No response requested.")],
        stop_reason="end_turn",
    )
    assert [
        e.text for e in norm.process_record(quoting) if e.kind == EventKind.AGENT_OUTPUT
    ] == ["No response requested."]


# ── Usage deduplication ───────────────────────────────────────────────────────


def test_result_note_emitted_once_per_message_id() -> None:
    # A turn's content can arrive as several same-id end_turn records; the
    # synthesized note (and the usage it carries) must fire exactly once, not
    # once per record, or it duplicates and inflates token totals.
    norm = TranscriptNormalizer()
    usage = {"input_tokens": 100, "output_tokens": 50}
    r1 = _assistant_record(
        "msgX", [_text_block("a")], stop_reason="end_turn", usage=usage
    )
    events1 = norm.process_record(r1)
    result1 = next(e for e in events1 if e.metadata.get("method") == "result")
    assert result1.metadata["usage"] == usage

    # Second record, same message.id, also end_turn → no second note.
    r2 = _assistant_record(
        "msgX", [_text_block("b")], stop_reason="end_turn", usage=usage
    )
    events2 = norm.process_record(r2)
    assert not any(e.metadata.get("method") == "result" for e in events2)


def test_split_thinking_then_text_emits_single_result_after_text() -> None:
    # The real-world duplicate: a turn's final message arrives as a thinking
    # record then a text record, both stamped end_turn. Exactly one note must
    # fire, and after the visible text — not prematurely off the thinking record
    # (which also flickered the status idle→running→idle).
    norm = TranscriptNormalizer()
    r_think = _assistant_record(
        "msgT", [{"type": "thinking", "thinking": "hmm"}], stop_reason="end_turn"
    )
    r_text = _assistant_record("msgT", [_text_block("Got it")], stop_reason="end_turn")

    assert norm.process_record(r_think) == []

    ev_text = norm.process_record(r_text)
    assert [e.kind for e in ev_text] == [
        EventKind.AGENT_OUTPUT,
        EventKind.SYSTEM_NOTE,
    ]
    note = ev_text[1]
    assert note.metadata["method"] == "result"
    assert note.status == SessionStatus.IDLE


def test_thinking_only_abnormal_stop_emits_note_immediately() -> None:
    # Only an end_turn message splits thinking/text across records. An abnormal
    # termination (max_tokens hit mid-thinking) has no text sibling coming, so
    # the note must fire on the thinking record rather than be deferred forever.
    norm = TranscriptNormalizer()
    record = _assistant_record(
        "msgK",
        [{"type": "thinking", "thinking": "long thought"}],
        stop_reason="max_tokens",
    )
    note = next(
        e for e in norm.process_record(record) if e.metadata.get("method") == "result"
    )
    assert note.status == SessionStatus.IDLE
    assert note.metadata["stop_reason"] == "max_tokens"


def _narration_record(
    uuid: str, message_id: str, content: list[dict], stop_reason: str = "tool_use"
) -> dict:
    return {
        **_assistant_record(message_id, content, stop_reason=stop_reason),
        "uuid": uuid,
    }


def test_narration_thinking_emits_progress_output() -> None:
    norm = TranscriptNormalizer()
    record = _narration_record(
        "rec-1",
        "msgN",
        [thinking_block("Found two issues so far."), _tool_use_block("t1", "Bash", {})],
    )
    events = norm.process_record(record)
    assert [e.kind for e in events] == [EventKind.AGENT_OUTPUT, EventKind.TOOL_CALL]
    progress = events[0]
    assert progress.text == "Found two issues so far."
    assert progress.status == SessionStatus.RUNNING
    assert progress.metadata == {
        "method": "assistant.progress",
        "item_id": "claude-progress:rec-1:0",
        "item_kind": "progress",
        "status": SessionStatus.RUNNING,
    }


def test_ordinary_and_empty_thinking_stay_hidden() -> None:
    norm = TranscriptNormalizer()
    record = _narration_record(
        "rec-1",
        "msgN",
        [
            thinking_block("private reasoning", label=b"thinking"),
            thinking_block("   ", label=b"narration"),
            {"type": "thinking", "thinking": "unsigned"},
        ],
    )
    assert norm.process_record(record) == []


def test_multiple_narration_blocks_in_one_record_stay_distinct() -> None:
    norm = TranscriptNormalizer()
    record = _narration_record(
        "rec-1",
        "msgN",
        [
            thinking_block("First."),
            thinking_block("Second."),
            _tool_use_block("t1", "Bash", {}),
        ],
    )
    events = norm.process_record(record)
    assert [(e.kind, e.text) for e in events[:2]] == [
        (EventKind.AGENT_OUTPUT, "First."),
        (EventKind.AGENT_OUTPUT, "Second."),
    ]
    assert events[2].kind == EventKind.TOOL_CALL
    assert [e.metadata["item_id"] for e in events[:2]] == [
        "claude-progress:rec-1:0",
        "claude-progress:rec-1:1",
    ]


def test_narration_only_end_turn_defers_note_to_text_sibling() -> None:
    norm = TranscriptNormalizer()
    narration = norm.process_record(
        _narration_record("rec-1", "msgN", [thinking_block("Wrapping up.")], "end_turn")
    )
    assert [e.metadata["method"] for e in narration] == ["assistant.progress"]
    text = norm.process_record(
        _narration_record("rec-2", "msgN", [_text_block("Done.")], "end_turn")
    )
    assert [e.metadata["method"] for e in text] == ["assistant.text", "result"]


def test_narration_with_abnormal_stop_emits_note_after_it() -> None:
    norm = TranscriptNormalizer()
    events = norm.process_record(
        _narration_record("rec-1", "msgN", [thinking_block("Checking.")], "refusal")
    )
    assert [e.metadata["method"] for e in events] == ["assistant.progress", "result"]
    assert events[-1].status == SessionStatus.IDLE


def test_usage_counted_for_different_message_ids() -> None:
    norm = TranscriptNormalizer()
    usage = {"input_tokens": 100, "output_tokens": 50}
    r1 = _assistant_record(
        "msgA", [_text_block("a")], stop_reason="end_turn", usage=usage
    )
    r2 = _assistant_record(
        "msgB", [_text_block("b")], stop_reason="end_turn", usage=usage
    )
    events1 = norm.process_record(r1)
    events2 = norm.process_record(r2)
    result1 = next(e for e in events1 if e.metadata.get("method") == "result")
    result2 = next(e for e in events2 if e.metadata.get("method") == "result")
    assert result1.metadata["usage"] == usage
    assert result2.metadata["usage"] == usage


# ── User record handling ──────────────────────────────────────────────────────


def test_tool_result_emits_tool_result_event() -> None:
    norm = TranscriptNormalizer()
    record = _user_record([_tool_result_block("tu1", "file contents")])
    events = norm.process_record(record)
    assert len(events) == 1
    ev = events[0]
    assert ev.kind == EventKind.TOOL_RESULT
    assert ev.text == "file contents"
    assert ev.metadata["tool_use_id"] == "tu1"
    assert not ev.metadata["is_error"]
    assert ev.status == SessionStatus.RUNNING


def test_error_tool_result_sets_is_error() -> None:
    norm = TranscriptNormalizer()
    record = _user_record([_tool_result_block("tu2", "ENOENT", is_error=True)])
    events = norm.process_record(record)
    assert events[0].metadata["is_error"] is True


def test_generic_error_tool_result_stays_running() -> None:
    # A failing tool (not a user decline) does not end the turn — the agent
    # gets the error and continues — so status must stay RUNNING.
    norm = TranscriptNormalizer()
    record = _user_record([_tool_result_block("tu2", "ENOENT", is_error=True)])
    events = norm.process_record(record)
    assert all(e.status == SessionStatus.RUNNING for e in events)
    assert not any(e.kind == EventKind.SYSTEM_NOTE for e in events)


def test_user_rejected_tool_resolves_session_to_idle() -> None:
    # A declined tool aborts the turn back to the prompt with no terminal
    # stop_reason record, so the marker that follows must synthesize an idle
    # result or the session stays stuck running.
    norm = TranscriptNormalizer()
    record = _user_record(
        [_tool_result_block("tu3", "The tool use was rejected", is_error=True)]
    )
    record["toolUseResult"] = "User rejected tool use"
    record["toolDenialBeforeRun"] = True
    assert [e.kind for e in norm.process_record(record)] == [EventKind.TOOL_RESULT]

    [note] = norm.process_record(
        _user_record([_text_block("[Request interrupted by user for tool use]")])
    )
    assert note.status == SessionStatus.IDLE
    assert note.metadata["stop_reason"] == "tool_rejected"


_BASH_RESULT = {
    "stdout": "",
    "stderr": "",
    "interrupted": False,
    "isImage": False,
    "noOutputExpected": False,
}
_STOPPED_TASK = {
    "message": "Successfully stopped task",
    "task_id": "b0000abcd",
    "task_type": "local_bash",
    "command": "npm run dev",
}


@pytest.mark.parametrize(
    ("tool_use_result", "expected"),
    [
        (
            {
                "isAsync": True,
                "status": "async_launched",
                "agentId": "a0000000000000abc",
            },
            {"result_deferred": True, "background_task_id": "a0000000000000abc"},
        ),
        (
            {**_BASH_RESULT, "backgroundTaskId": "b0000abcd"},
            {"background_task_id": "b0000abcd"},
        ),
        (
            {
                **_BASH_RESULT,
                "backgroundTaskId": "b0000abcd",
                "timedOutAfterMs": 120000,
            },
            {"background_task_id": "b0000abcd"},
        ),
        (
            {"persistent": False, "taskId": "b1111abcd", "timeoutMs": 1800000},
            {"background_task_id": "b1111abcd"},
        ),
        (_STOPPED_TASK, {"stopped_task_id": "b0000abcd"}),
        # Results that start or stop no background task.
        (_BASH_RESULT, {}),
        ({"status": "completed", "agentId": "a0000000000000abc"}, {}),
        ({"success": True, "taskId": "1", "updatedFields": ["status"]}, {}),
        ({"message": "Done", "task_id": "b0000abcd"}, {}),
        ({"isAsync": True, "status": "async_launched"}, {"result_deferred": True}),
        ("Error: it failed", {}),
        (None, {}),
    ],
)
def test_task_result_metadata_is_read_from_the_structured_result(
    tool_use_result: Any, expected: dict[str, Any]
) -> None:
    record = _user_record([_tool_result_block("tu9", "launched")])
    record["toolUseResult"] = tool_use_result
    [event] = TranscriptNormalizer().process_record(record)

    assert event.kind == EventKind.TOOL_RESULT
    task_keys = {"result_deferred", "background_task_id", "stopped_task_id"}
    assert {k: v for k, v in event.metadata.items() if k in task_keys} == expected


def test_task_result_metadata_ignores_the_result_text() -> None:
    record = _user_record(
        [_tool_result_block("tu9", "running in background with ID: b0000abcd")]
    )
    record["toolUseResult"] = _BASH_RESULT
    [event] = TranscriptNormalizer().process_record(record)

    assert "background_task_id" not in event.metadata


# ── AskUserQuestion surfacing ───────────────────────────────────────────────


def _ask_question_block(tool_id: str) -> dict:
    return _tool_use_block(
        tool_id,
        "AskUserQuestion",
        {
            "questions": [
                {
                    "question": "Tabs or spaces?",
                    "header": "Indent",
                    "multiSelect": False,
                    "options": [{"label": "Tabs"}, {"label": "Spaces"}],
                }
            ]
        },
    )


def test_ask_question_surfaces_as_waiting_input() -> None:
    # Every AskUserQuestion is an answerable card, regardless of whether the
    # popup dismissal happened to line up with this exact record.
    norm = TranscriptNormalizer()
    record = _assistant_record(
        "msg1", [_ask_question_block("auq1")], stop_reason="tool_use"
    )
    events = norm.process_record(record)
    assert len(events) == 1
    ev = events[0]
    assert ev.kind == EventKind.TOOL_CALL
    assert ev.metadata["tool_name"] == "AskUserQuestion"
    assert ev.status == SessionStatus.WAITING_INPUT
    # Full questions payload is carried so the frontend renders the card.
    assert ev.metadata["payload"]["input"]["questions"][0]["question"] == (
        "Tabs or spaces?"
    )


def _question_dismissal(tool_use_id: str) -> dict:
    rejection = _user_record(
        [_tool_result_block(tool_use_id, "The tool use was rejected", is_error=True)]
    )
    rejection["toolUseResult"] = "User rejected tool use"
    return rejection


def _status_updates(events: list[NormalizedEvent]) -> list[SessionStatus | None]:
    return [e.status for e in events if e.kind is EventKind.STATUS_UPDATE]


def test_ask_question_swallows_rejection_and_ends_the_turn() -> None:
    # Esc-ing the popup to surface it makes the TUI write a "user rejected"
    # result; it must be dropped so the card stays answerable. The dismissal
    # reports the turn's end, which the runtime settles onto the open card.
    norm = TranscriptNormalizer()
    norm.process_record(
        _assistant_record("msg1", [_ask_question_block("auq1")], stop_reason="tool_use")
    )
    events = norm.process_record(_question_dismissal("auq1"))
    assert [e.kind for e in events] == [EventKind.STATUS_UPDATE]
    assert _status_updates(events) == [SessionStatus.IDLE]


def test_question_dismissal_ends_the_turn_after_a_sibling_tool_result() -> None:
    # A question asked alongside another tool: the sibling's result lands after
    # the card and marks the session running; the dismissal that follows ends
    # the turn.
    norm = TranscriptNormalizer()
    card = norm.process_record(
        _assistant_record(
            "msg1",
            [
                _tool_use_block("mon1", "Monitor", {"command": "tail -f log"}),
                _ask_question_block("auq1"),
            ],
            stop_reason="tool_use",
        )
    )
    assert card[-1].status == SessionStatus.WAITING_INPUT
    sibling = norm.process_record(
        _user_record([_tool_result_block("mon1", "Monitor started")])
    )
    assert sibling[-1].status == SessionStatus.RUNNING

    events = norm.process_record(_question_dismissal("auq1"))

    assert not [e for e in events if e.kind is EventKind.TOOL_RESULT]
    assert events[-1].kind is EventKind.STATUS_UPDATE
    assert events[-1].status == SessionStatus.IDLE
    # The interrupt marker that follows adds no note and settles the turn again.
    marker = norm.process_record(
        _user_record([_text_block("[Request interrupted by user for tool use]")])
    )
    assert [e.kind for e in marker] == [EventKind.STATUS_UPDATE]
    assert _status_updates(marker) == [SessionStatus.IDLE]
    assert norm.process_record({"type": "system", "subtype": "turn_duration"}) == []


def test_ask_question_genuine_failure_surfaces_as_result() -> None:
    # A non-dismissal terminal result (validation error, timeout) for a
    # surfaced question is NOT a "user rejected" artifact: it must surface as a
    # tool_result so the frontend renders the question closed-unanswered rather
    # than falsely keeping it open.
    norm = TranscriptNormalizer()
    norm.process_record(
        _assistant_record("msg1", [_ask_question_block("auq1")], stop_reason="tool_use")
    )
    failure = _user_record(
        [
            _tool_result_block(
                "auq1", "InputValidationError: AskUserQuestion failed", is_error=True
            )
        ]
    )
    events = norm.process_record(failure)
    result = next(e for e in events if e.kind == EventKind.TOOL_RESULT)
    assert result.metadata["tool_use_id"] == "auq1"
    assert result.metadata["is_error"] is True


def test_injected_task_notification_produces_no_events() -> None:
    norm = TranscriptNormalizer()
    record = _user_record("<task-notification>some harness turn</task-notification>")
    assert norm.process_record(record) == []


def test_injected_context_summary_produces_no_events() -> None:
    norm = TranscriptNormalizer()
    record = _user_record(
        "This session is being continued from a previous conversation."
    )
    assert norm.process_record(record) == []


def test_plain_text_user_turn_produces_no_events() -> None:
    # Non-tool-result, non-injected user text is already recorded by Waypoint
    # on input; the normalizer drops it to avoid duplication.
    norm = TranscriptNormalizer()
    record = _user_record([{"type": "text", "text": "hello"}])
    assert norm.process_record(record) == []


# ── TUI-only record types are dropped ────────────────────────────────────────


@pytest.mark.parametrize(
    "rec_type",
    [
        "mode",
        "permission-mode",
        "file-history-snapshot",
        "last-prompt",
        "ai-title",
        "attachment",
        "pr-link",
        "system",
        "unknown-future-type",
    ],
)
def test_tui_only_records_dropped(rec_type: str) -> None:
    norm = TranscriptNormalizer()
    assert norm.process_record({"type": rec_type, "data": {}}) == []


# ── Interleaved record scenario ───────────────────────────────────────────────


def test_interleaved_tool_use_and_tool_result() -> None:
    """Simulate the real-transcript pattern: same message.id spans multiple
    assistant records interleaved with user tool_result records."""
    norm = TranscriptNormalizer()
    usage = {"input_tokens": 200, "output_tokens": 80}

    # First assistant record: tool_use block
    r1 = _assistant_record(
        "msgM",
        [_tool_use_block("tu1", "Read", {"file_path": "foo.py"})],
        stop_reason="tool_use",
        usage=usage,
    )
    # User record: tool_result
    r2 = _user_record([_tool_result_block("tu1", "# contents")])
    # Second assistant record: same message.id, text + end_turn
    r3 = _assistant_record(
        "msgM",
        [_text_block("I see.")],
        stop_reason="end_turn",
        usage=usage,
    )

    ev1 = norm.process_record(r1)
    ev2 = norm.process_record(r2)
    ev3 = norm.process_record(r3)

    # First record: one TOOL_CALL, no result
    assert len(ev1) == 1
    assert ev1[0].kind == EventKind.TOOL_CALL
    # User record: one TOOL_RESULT
    assert len(ev2) == 1
    assert ev2[0].kind == EventKind.TOOL_RESULT
    # Second record: AGENT_OUTPUT + synthesized SYSTEM_NOTE result
    kinds3 = [e.kind for e in ev3]
    assert EventKind.AGENT_OUTPUT in kinds3
    assert EventKind.SYSTEM_NOTE in kinds3
    # Usage must appear in second record's result (first_seen was True on r1, so
    # r3 with same id is not first_seen → usage dict should be empty)
    result3 = next(e for e in ev3 if e.metadata.get("method") == "result")
    assert result3.metadata["usage"] == {}


# ── file-edit diff previews ───────────────────────────────────────────────────


def test_write_result_attaches_add_diff_preview() -> None:
    norm = TranscriptNormalizer()
    norm.process_record(
        _assistant_record(
            "msgW",
            [_tool_use_block("tu1", "Write", {"file_path": "a.py"})],
            stop_reason="tool_use",
        )
    )
    events = norm.process_record(
        _edit_result_record(
            "tu1",
            {"type": "create", "filePath": "/repo/a.py", "content": "x = 1\n"},
        )
    )
    result = next(e for e in events if e.kind == EventKind.TOOL_RESULT)
    preview = result.metadata["diff_preview"]
    assert preview["phase"] == "applied"
    file = preview["files"][0]
    assert file["change_type"] == "add"
    assert file["path"] == "/repo/a.py"
    assert file["additions"] == 1


def test_edit_result_attaches_update_diff_from_structured_patch() -> None:
    norm = TranscriptNormalizer()
    norm.process_record(
        _assistant_record(
            "msgE",
            [_tool_use_block("tu1", "Edit", {"file_path": "a.py"})],
            stop_reason="tool_use",
        )
    )
    events = norm.process_record(
        _edit_result_record(
            "tu1",
            {
                "type": "update",
                "filePath": "/repo/a.py",
                "structuredPatch": [
                    {
                        "oldStart": 1,
                        "oldLines": 1,
                        "newStart": 1,
                        "newLines": 2,
                        "lines": [" keep", "+added"],
                    }
                ],
            },
        )
    )
    result = next(e for e in events if e.kind == EventKind.TOOL_RESULT)
    file = result.metadata["diff_preview"]["files"][0]
    assert file["change_type"] == "update"
    assert "@@ -1,1 +1,2 @@" in file["diff"]
    assert "+added" in file["diff"]
    assert file["additions"] == 1


def _update_result_record(tool_use_id: str, structured_patch: list) -> dict:
    return _edit_result_record(
        tool_use_id,
        {
            "type": "update",
            "filePath": "/repo/a.py",
            "structuredPatch": structured_patch,
        },
    )


def _diff_from_edit(tool_name: str, structured_patch: list[dict]) -> dict:
    norm = TranscriptNormalizer()
    norm.process_record(
        _assistant_record(
            "msg",
            [_tool_use_block("tu1", tool_name, {"file_path": "a.py"})],
            stop_reason="tool_use",
        )
    )
    events = norm.process_record(_update_result_record("tu1", structured_patch))
    result = next(e for e in events if e.kind == EventKind.TOOL_RESULT)
    return result.metadata["diff_preview"]["files"][0]


def test_multiedit_multi_hunk_patch_preserves_order_and_counts() -> None:
    file = _diff_from_edit(
        "MultiEdit",
        [
            {
                "oldStart": 1,
                "oldLines": 1,
                "newStart": 1,
                "newLines": 2,
                "lines": [" a", "+b"],
            },
            {
                "oldStart": 10,
                "oldLines": 2,
                "newStart": 11,
                "newLines": 1,
                "lines": [" c", "-d"],
            },
        ],
    )
    diff = file["diff"]
    assert "@@ -1,1 +1,2 @@" in diff
    assert "@@ -10,2 +11,1 @@" in diff
    assert diff.index("@@ -1,1") < diff.index("@@ -10,2")
    assert file["additions"] == 1
    assert file["deletions"] == 1


def test_structured_patch_deletion_and_no_newline_marker() -> None:
    file = _diff_from_edit(
        "Edit",
        [
            {
                "oldStart": 1,
                "oldLines": 2,
                "newStart": 1,
                "newLines": 1,
                "lines": [" keep", "-gone", "\\ No newline at end of file"],
            },
        ],
    )
    assert "-gone" in file["diff"]
    assert "\\ No newline at end of file" in file["diff"]
    # The marker line must not be counted as a deletion.
    assert file["deletions"] == 1
    assert file["additions"] == 0


def test_structured_patch_non_int_counters_coerced_to_zero() -> None:
    file = _diff_from_edit(
        "Edit",
        [{"oldStart": None, "newStart": "x", "lines": [" a", "+b"]}],
    )
    assert "@@ -0,0 +0,0 @@" in file["diff"]
    assert "+b" in file["diff"]


def test_structured_patch_all_hunks_malformed_yields_no_preview() -> None:
    norm = TranscriptNormalizer()
    norm.process_record(
        _assistant_record(
            "msg",
            [_tool_use_block("tu1", "Edit", {"file_path": "a.py"})],
            stop_reason="tool_use",
        )
    )
    events = norm.process_record(
        _update_result_record("tu1", ["not-a-dict", {"no_lines": True}])
    )
    result = next(e for e in events if e.kind == EventKind.TOOL_RESULT)
    assert "diff_preview" not in result.metadata


def test_non_edit_tool_result_has_no_diff_preview() -> None:
    norm = TranscriptNormalizer()
    norm.process_record(
        _assistant_record(
            "msgR",
            [_tool_use_block("tu1", "Read", {"file_path": "a.py"})],
            stop_reason="tool_use",
        )
    )
    events = norm.process_record(_user_record([_tool_result_block("tu1", "data")]))
    result = next(e for e in events if e.kind == EventKind.TOOL_RESULT)
    assert "diff_preview" not in result.metadata


def test_failed_edit_result_has_no_diff_preview() -> None:
    norm = TranscriptNormalizer()
    norm.process_record(
        _assistant_record(
            "msgF",
            [_tool_use_block("tu1", "Edit", {"file_path": "a.py"})],
            stop_reason="tool_use",
        )
    )
    events = norm.process_record(
        _edit_result_record(
            "tu1",
            {"type": "update", "filePath": "/repo/a.py", "structuredPatch": []},
            is_error=True,
        )
    )
    result = next(e for e in events if e.kind == EventKind.TOOL_RESULT)
    assert "diff_preview" not in result.metadata


def test_rejected_file_edit_has_no_diff_preview() -> None:
    norm = TranscriptNormalizer()
    norm.process_record(
        _assistant_record(
            "msgX",
            [_tool_use_block("tu1", "Edit", {"file_path": "a.py"})],
            stop_reason="tool_use",
        )
    )
    rejection = {
        "type": "user",
        "message": {"content": [_tool_result_block("tu1", "denied", is_error=True)]},
        "toolUseResult": "User rejected tool use",
    }
    [result] = norm.process_record(rejection)
    assert result.kind == EventKind.TOOL_RESULT
    assert "diff_preview" not in result.metadata


# ── compaction ────────────────────────────────────────────────────────────────


def _compact_boundary_record(trigger: str, pre_tokens: int | None = None) -> dict:
    meta: dict = {"trigger": trigger}
    if pre_tokens is not None:
        meta["preTokens"] = pre_tokens
    return {
        "type": "system",
        "subtype": "compact_boundary",
        "content": "Conversation compacted",
        "compactMetadata": meta,
    }


def test_manual_compact_resolves_session_to_idle() -> None:
    norm = TranscriptNormalizer()
    events = norm.process_record(_compact_boundary_record("manual", pre_tokens=89941))
    assert len(events) == 1
    ev = events[0]
    assert ev.kind == EventKind.SYSTEM_NOTE
    assert ev.status == SessionStatus.IDLE
    assert ev.metadata["stop_reason"] == "compact"
    assert "89941" in ev.text


def test_manual_compact_without_pre_tokens_uses_plain_text() -> None:
    norm = TranscriptNormalizer()
    events = norm.process_record(_compact_boundary_record("manual"))
    assert events[0].text == "Context compacted"


def test_auto_compact_emits_no_event() -> None:
    norm = TranscriptNormalizer()
    assert (
        norm.process_record(_compact_boundary_record("auto", pre_tokens=120000)) == []
    )


def test_compact_boundary_without_metadata_emits_no_event() -> None:
    # Missing compactMetadata means no trigger, so it cannot be confirmed manual.
    norm = TranscriptNormalizer()
    record = {"type": "system", "subtype": "compact_boundary"}
    assert norm.process_record(record) == []


def test_compact_summary_user_record_still_dropped() -> None:
    norm = TranscriptNormalizer()
    record = _user_record(
        "This session is being continued from a previous conversation"
    )
    assert norm.process_record(record) == []


def test_local_command_resolves_session_to_idle_with_stdout() -> None:
    # A rejected /compact (and other builtin local commands) prints a
    # local_command record and runs no turn, leaving the send-flipped RUNNING
    # status unresolved without this.
    norm = TranscriptNormalizer()
    record = {
        "type": "system",
        "subtype": "local_command",
        "content": "<local-command-stdout>Not enough messages to compact.</local-command-stdout>",
    }
    events = norm.process_record(record)
    assert len(events) == 1
    ev = events[0]
    assert ev.kind == EventKind.SYSTEM_NOTE
    assert ev.status == SessionStatus.IDLE
    assert ev.metadata["stop_reason"] == "local_command"
    assert ev.text == "Not enough messages to compact."


def test_local_command_without_stdout_falls_back_to_generic_note() -> None:
    norm = TranscriptNormalizer()
    record = {"type": "system", "subtype": "local_command", "content": ""}
    events = norm.process_record(record)
    assert events[0].text == "Command complete"
    assert events[0].status == SessionStatus.IDLE


def test_local_command_joins_multiple_output_blocks() -> None:
    norm = TranscriptNormalizer()
    record = {
        "type": "system",
        "subtype": "local_command",
        "content": (
            "<local-command-stdout>first</local-command-stdout>"
            "ignored between blocks"
            "<local-command-stderr>second</local-command-stderr>"
        ),
    }
    assert norm.process_record(record)[0].text == "first\nsecond"


def test_local_command_stdout_is_truncated() -> None:
    norm = TranscriptNormalizer()
    body = "x" * 1000
    record = {
        "type": "system",
        "subtype": "local_command",
        "content": f"<local-command-stdout>{body}</local-command-stdout>",
    }
    text = norm.process_record(record)[0].text
    assert len(text) <= 500
    assert text.endswith("…")


# ── result text formatting ────────────────────────────────────────────────────


def test_result_text_includes_output_tokens() -> None:
    norm = TranscriptNormalizer()
    record = _assistant_record(
        "msg1",
        [_text_block("ok")],
        stop_reason="end_turn",
        usage={"input_tokens": 10, "output_tokens": 42},
    )
    events = norm.process_record(record)
    result = next(e for e in events if e.metadata.get("method") == "result")
    assert "42" in result.text


def test_result_text_non_end_turn_stop_reason() -> None:
    norm = TranscriptNormalizer()
    record = _assistant_record(
        "msg1",
        [_text_block("ok")],
        stop_reason="max_tokens",
        usage={"input_tokens": 10, "output_tokens": 5},
    )
    events = norm.process_record(record)
    result = next(e for e in events if e.metadata.get("method") == "result")
    assert "max_tokens" in result.text


# ── Task tool handling ────────────────────────────────────────────────────────


def _task_create_block(tool_id: str, subject: str, status: str = "pending") -> dict:
    return _tool_use_block(
        tool_id, "TaskCreate", {"subject": subject, "status": status}
    )


def _task_update_block(
    tool_id: str, task_id: str, status: str, subject: str | None = None
) -> dict:
    inp: dict = {"taskId": task_id, "status": status}
    if subject is not None:
        inp["subject"] = subject
    return _tool_use_block(tool_id, "TaskUpdate", inp)


def _task_create_result(tool_use_id: str, task_id: str) -> dict:
    return _tool_result_block(tool_use_id, f"Task #{task_id} created successfully")


def _snapshot_event(events: list) -> "NormalizedEvent":
    return next(
        e for e in events if e.metadata.get("method") == "assistant.task_update"
    )


def test_task_create_assistant_emits_no_event() -> None:
    norm = TranscriptNormalizer()
    record = _assistant_record(
        "msg1", [_task_create_block("tc1", "Write tests")], stop_reason="tool_use"
    )
    events = norm.process_record(record)
    assert events == []


def test_task_create_result_emits_snapshot() -> None:
    norm = TranscriptNormalizer()
    norm.process_record(
        _assistant_record(
            "msg1", [_task_create_block("tc1", "Write tests")], stop_reason="tool_use"
        )
    )
    events = norm.process_record(_user_record([_task_create_result("tc1", "42")]))
    assert len(events) == 1
    ev = events[0]
    assert ev.kind == EventKind.TOOL_RESULT
    assert ev.metadata["method"] == "assistant.task_update"
    assert ev.metadata["tool_name"] == "TodoWrite"
    assert ev.metadata["item_type"] == "todo_list"
    todos = ev.metadata["payload"]["input"]["todos"]
    assert len(todos) == 1
    assert todos[0]["content"] == "Write tests"
    assert todos[0]["status"] == "pending"


def test_task_create_result_not_emitted_as_raw_tool_result() -> None:
    norm = TranscriptNormalizer()
    norm.process_record(
        _assistant_record(
            "msg1", [_task_create_block("tc1", "Do work")], stop_reason="tool_use"
        )
    )
    events = norm.process_record(_user_record([_task_create_result("tc1", "1")]))
    assert not any(e.metadata.get("method") == "user.tool_result" for e in events)


def test_task_update_emits_snapshot_with_status_change() -> None:
    norm = TranscriptNormalizer()
    # Create a task first
    norm.process_record(
        _assistant_record(
            "msg1", [_task_create_block("tc1", "Fix bug")], stop_reason="tool_use"
        )
    )
    norm.process_record(_user_record([_task_create_result("tc1", "1")]))
    # Now update it
    events = norm.process_record(
        _assistant_record(
            "msg2",
            [_task_update_block("tu2", "1", "in_progress", "Fix bug now")],
            stop_reason="tool_use",
        )
    )
    snapshot_ev = _snapshot_event(events)
    todos = snapshot_ev.metadata["payload"]["input"]["todos"]
    assert todos[0]["status"] == "in_progress"
    assert todos[0]["content"] == "Fix bug now"


def test_task_update_result_is_suppressed() -> None:
    norm = TranscriptNormalizer()
    norm.process_record(
        _assistant_record(
            "msg1", [_task_create_block("tc1", "Task A")], stop_reason="tool_use"
        )
    )
    norm.process_record(_user_record([_task_create_result("tc1", "1")]))
    norm.process_record(
        _assistant_record(
            "msg2",
            [_task_update_block("tu2", "1", "completed")],
            stop_reason="tool_use",
        )
    )
    # The tool_result for the TaskUpdate should be silently dropped
    events = norm.process_record(
        _user_record([_tool_result_block("tu2", "Task updated")])
    )
    assert events == []


def test_task_get_list_suppressed_no_snapshot() -> None:
    for tool_name in ("TaskGet", "TaskList"):
        n = TranscriptNormalizer()
        events = n.process_record(
            _assistant_record(
                "msg1",
                [_tool_use_block("tg1", tool_name, {"taskId": "1"})],
                stop_reason="tool_use",
            )
        )
        assert events == [], f"{tool_name} should emit no events"
        # result is also suppressed
        result_events = n.process_record(
            _user_record([_tool_result_block("tg1", "some result")])
        )
        assert result_events == [], f"{tool_name} result should be suppressed"


def test_task_tool_use_not_emitted_as_tool_call() -> None:
    for tool_name in ("TaskCreate", "TaskUpdate", "TaskGet", "TaskList"):
        n = TranscriptNormalizer()
        events = n.process_record(
            _assistant_record(
                "msg1",
                [_tool_use_block("x1", tool_name, {"subject": "t", "taskId": "1"})],
                stop_reason="tool_use",
            )
        )
        assert not any(
            e.kind == EventKind.TOOL_CALL for e in events
        ), f"{tool_name} must not emit TOOL_CALL"


def test_task_card_item_id_stable_within_group() -> None:
    norm = TranscriptNormalizer()
    # Create two tasks
    norm.process_record(
        _assistant_record(
            "msg1",
            [
                _task_create_block("tc1", "Task A"),
                _task_create_block("tc2", "Task B"),
            ],
            stop_reason="tool_use",
        )
    )
    ev1 = norm.process_record(_user_record([_task_create_result("tc1", "1")]))
    ev2 = norm.process_record(_user_record([_task_create_result("tc2", "2")]))
    id1 = ev1[0].metadata["item_id"]
    id2 = ev2[0].metadata["item_id"]
    assert id1 == id2, "item_id must be stable across snapshots in same group"


def test_task_card_item_id_rotates_for_new_group() -> None:
    norm = TranscriptNormalizer()
    # First group: one task, completed
    norm.process_record(
        _assistant_record(
            "msg1", [_task_create_block("tc1", "Task A")], stop_reason="tool_use"
        )
    )
    ev1 = norm.process_record(_user_record([_task_create_result("tc1", "1")]))
    # Mark as deleted (empties tracker)
    norm.process_record(
        _assistant_record(
            "msg2",
            [_task_update_block("tu2", "1", "deleted")],
            stop_reason="tool_use",
        )
    )
    norm.process_record(_user_record([_tool_result_block("tu2", "ok")]))
    # Second group: new task
    norm.process_record(
        _assistant_record(
            "msg3", [_task_create_block("tc3", "Task B")], stop_reason="tool_use"
        )
    )
    ev2 = norm.process_record(_user_record([_task_create_result("tc3", "2")]))
    id1 = ev1[0].metadata["item_id"]
    id2 = ev2[0].metadata["item_id"]
    assert id1 != id2, "item_id must rotate when a new task group starts"


def test_non_task_tool_use_in_same_record_still_emits_tool_call() -> None:
    norm = TranscriptNormalizer()
    record = _assistant_record(
        "msg1",
        [
            _task_create_block("tc1", "Task A"),
            _tool_use_block("bash1", "Bash", {"command": "ls"}),
        ],
        stop_reason="tool_use",
    )
    events = norm.process_record(record)
    tool_call_events = [e for e in events if e.kind == EventKind.TOOL_CALL]
    assert len(tool_call_events) == 1
    assert tool_call_events[0].metadata["tool_name"] == "Bash"


def test_send_user_file_tags_capture_and_suppresses_result() -> None:
    norm = TranscriptNormalizer()
    block = _tool_use_block(
        "tu-suf",
        "SendUserFile",
        {"files": ["out/report.md", "chart.png"], "caption": "here"},
    )
    events = norm.process_record(
        _assistant_record("m1", [block], stop_reason="tool_use")
    )
    calls = [e for e in events if e.kind == EventKind.TOOL_CALL]
    assert len(calls) == 1
    ev = calls[0]
    assert ev.metadata["tool_name"] == "SendUserFile"
    assert ev.metadata["capture_host_files"] == ["out/report.md", "chart.png"]

    result_events = norm.process_record(
        _user_record([_tool_result_block("tu-suf", "sent")])
    )
    assert not any(e.kind == EventKind.TOOL_RESULT for e in result_events)


def test_send_user_file_without_files_omits_capture_key() -> None:
    norm = TranscriptNormalizer()
    block = _tool_use_block("tu-suf2", "SendUserFile", {"caption": "no files"})
    events = norm.process_record(
        _assistant_record("m1", [block], stop_reason="tool_use")
    )
    calls = [e for e in events if e.kind == EventKind.TOOL_CALL]
    assert len(calls) == 1
    assert "capture_host_files" not in calls[0].metadata


# ── typed prompts ─────────────────────────────────────────────────────────────

_STAMP = "2026-01-02T03:04:05.000Z"
_HUMAN = {"kind": "human"}


def _typed_record(content: Any, **fields: Any) -> dict[str, Any]:
    message = {"role": "user", "content": content}
    return {"type": "user", "timestamp": _STAMP, "message": message, **fields}


def _command_record(name: str, args: str = "", **fields: Any) -> dict[str, Any]:
    content = (
        f"<command-name>/{name}</command-name>\n"
        f"            <command-message>{name}</command-message>\n"
        f"            <command-args>{args}</command-args>"
    )
    return _typed_record(content, **fields)


def _queued(origin: str, kind: str = "queued_command") -> dict[str, Any]:
    attachment = {"type": kind, "origin": {"kind": origin}, "prompt": "and test"}
    return {"type": "attachment", "timestamp": _STAMP, "attachment": attachment}


@pytest.mark.parametrize(
    "record, typed",
    [
        (_typed_record("start the build", origin=_HUMAN), "start the build"),
        # Entered while a turn ran, and taken into it.
        (_queued("human"), "and test"),
        # A custom command or skill, which names its message first.
        (
            _typed_record(
                "<command-message>loop-revise</command-message>\n"
                "<command-name>/loop-revise</command-name>\n"
                "<command-args>the whole branch\nand docs</command-args>",
                origin=_HUMAN,
            ),
            "/loop-revise the whole branch\nand docs",
        ),
        # A built-in command records no origin.
        (_command_record("compact"), "/compact"),
        (
            {
                "type": "system",
                "subtype": "local_command",
                "timestamp": _STAMP,
                "content": _command_record("context")["message"]["content"],
            },
            "/context",
        ),
        (_typed_record("<bash-input>ls -l</bash-input>"), "!ls -l"),
        (
            _typed_record("<bash-stdout>a</bash-stdout><bash-stderr></bash-stderr>"),
            None,
        ),
        (_typed_record("start the build", origin={"kind": "task-notification"}), None),
        (_typed_record([{"type": "text"}], origin=_HUMAN), None),
        ({"type": "user", "origin": _HUMAN, "message": {"content": "no time"}}, None),
        (_queued("task-notification"), None),
        (_queued("human", kind="file"), None),
    ],
)
def test_typed_prompt(record: dict[str, Any], typed: str | None) -> None:
    at = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

    queued = record["type"] == "attachment"
    assert typed_prompt(record) == (
        None if typed is None else TypedPrompt(typed, at, queued, ANY)
    )


@pytest.mark.parametrize(
    "record, local_command",
    [
        (_typed_record("start the build", origin=_HUMAN), False),
        (_queued("human"), False),
        # A custom command or skill starts a turn.
        (_command_record("loop-revise", origin=_HUMAN), False),
        (_command_record("compact"), True),
        (
            {
                "type": "system",
                "subtype": "local_command",
                "timestamp": _STAMP,
                "content": _command_record("context")["message"]["content"],
            },
            True,
        ),
    ],
    ids=["message", "queued", "custom", "built-in", "local"],
)
def test_a_command_the_cli_runs_itself_is_marked(
    record: dict[str, Any], local_command: bool
) -> None:
    prompt = typed_prompt(record)

    assert prompt is not None and prompt.local_command is local_command


def test_a_prompt_entered_behind_another_is_marked_queued() -> None:
    prompt = typed_prompt(
        _typed_record("and test", origin=_HUMAN, promptSource="queued")
    )

    assert prompt is not None and prompt.queued


def test_a_typed_prompt_matches_the_message_that_types_it() -> None:
    prompt = TypedPrompt("run the tests\nnow ", datetime.now(UTC))

    # Control characters are never typed.
    assert prompt.matches("run\x1b the tests\r\nnow")
    assert not prompt.matches("run the tests")
