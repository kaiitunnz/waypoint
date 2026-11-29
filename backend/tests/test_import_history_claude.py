import json
from datetime import UTC, datetime

from claude_signatures import thinking_block
from waypoint.backends.claude_code.history import (
    convert_transcript_records,
    read_local_claude_history,
    read_local_claude_token_usage_history,
    token_usage_records_from_history,
)
from waypoint.backends.claude_code.models import make_context_window_resolver
from waypoint.backends.claude_code.threads import read_local_claude_transcript
from waypoint.backends.claude_tty.normalize import TranscriptNormalizer
from waypoint.schemas import BackendModelOption, EventKind


def _assistant_text(
    msg_id: str,
    text: str,
    stop_reason: str = "tool_use",
    ts: str = "2026-04-29T15:47:09.826Z",
) -> dict:
    return {
        "type": "assistant",
        "timestamp": ts,
        "message": {
            "id": msg_id,
            "content": [{"type": "text", "text": text}],
            "stop_reason": stop_reason,
        },
    }


def _assistant_tool_use(
    msg_id: str,
    tool_use_id: str,
    name: str,
    inp: dict,
    ts: str = "2026-04-29T15:47:10.000Z",
) -> dict:
    return {
        "type": "assistant",
        "timestamp": ts,
        "message": {
            "id": msg_id,
            "content": [
                {"type": "tool_use", "id": tool_use_id, "name": name, "input": inp}
            ],
            "stop_reason": "tool_use",
        },
    }


def _user_text(text: str, ts: str = "2026-04-29T15:47:08.000Z") -> dict:
    return {"type": "user", "timestamp": ts, "message": {"content": text}}


def _user_tool_result(
    tool_use_id: str,
    result: str,
    is_error: bool = False,
    ts: str = "2026-04-29T15:47:11.000Z",
) -> dict:
    return {
        "type": "user",
        "timestamp": ts,
        "message": {
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": result,
                    "is_error": is_error,
                }
            ]
        },
    }


def _injected_notification(ts: str = "2026-04-29T15:47:12.000Z") -> dict:
    return {
        "type": "user",
        "timestamp": ts,
        "message": {"content": "<task-notification>ping</task-notification>"},
    }


def test_convert_transcript_records_orders_and_pairs_tool_use() -> None:
    records = [
        _user_text("Please fix the bug"),
        _assistant_tool_use("msg1", "tu1", "Bash", {"command": "ls"}),
        _user_tool_result("tu1", "file1\nfile2"),
        _assistant_text("msg2", "Done", stop_reason="end_turn"),
    ]

    events = convert_transcript_records("sess-1", records)

    assert [e.kind for e in events] == [
        EventKind.USER_INPUT,
        EventKind.TOOL_CALL,
        EventKind.TOOL_RESULT,
        EventKind.AGENT_OUTPUT,
    ]
    assert events[0].text == "Please fix the bug"

    call, result = events[1], events[2]
    assert call.metadata["tool_use_id"] == "tu1"
    assert call.metadata["item_id"] == "tu1"
    assert call.metadata["tool_name"] == "Bash"
    assert result.metadata["tool_use_id"] == "tu1"
    assert result.metadata["item_id"] == "tu1"
    assert result.text == "file1\nfile2"

    assert events[3].text == "Done"
    assert all(e.session_id == "sess-1" for e in events)


def test_convert_transcript_records_skips_injected_turns() -> None:
    records = [
        _injected_notification(),
        _assistant_text("msg1", "hi", stop_reason="end_turn"),
    ]

    events = convert_transcript_records("sess-1", records)

    assert [e.kind for e in events] == [EventKind.AGENT_OUTPUT]


def _task_notification_record(
    content: str, ts: str = "2026-04-29T15:47:12.000Z", uuid: str = "rec-uuid"
) -> dict:
    return {
        "type": "user",
        "timestamp": ts,
        "uuid": uuid,
        "origin": {"kind": "task-notification"},
        "message": {"content": content},
    }


def test_import_task_notification_emits_system_note_without_capture() -> None:
    content = (
        "<task-notification><task-id>t1</task-id>"
        "<output-file>/tmp/tasks/t1.output</output-file><status>completed</status>"
        '<summary>Agent "Review" finished</summary><result>report</result>'
        "</task-notification>"
    )
    events = convert_transcript_records("sess-1", [_task_notification_record(content)])

    assert len(events) == 1
    ev = events[0]
    assert ev.kind == EventKind.SYSTEM_NOTE
    assert ev.metadata["method"] == "task_notification"
    payload = ev.metadata["task_notification"]
    assert payload["kind"] == "agent"
    assert payload["id"] == "rec-uuid"
    # Import never re-runs ephemeral output-file capture.
    assert "capture_host_files" not in ev.metadata
    assert "capture_host_text" not in ev.metadata
    assert payload["output_available"] is False
    # The report is the inline body, so nothing durable is missing to explain.
    assert payload["output_unavailable_reason"] is None
    # The preview is still carried, and the source timestamp is preserved.
    assert payload["result_preview"] == "report"
    assert ev.ts == datetime(2026, 4, 29, 15, 47, 12, tzinfo=UTC)


def test_import_task_notification_matches_live_contract() -> None:
    content = (
        "<task-notification><task-id>m1</task-id>"
        '<summary>Monitor event: "watch"</summary><event>FAIL</event>'
        "</task-notification>"
    )
    events = convert_transcript_records("sess-1", [_task_notification_record(content)])
    assert len(events) == 1
    payload = events[0].metadata["task_notification"]
    assert payload["kind"] == "monitor"
    assert payload["event"] == "FAIL"
    assert "capture_host_files" not in events[0].metadata
    assert "capture_host_text" not in events[0].metadata


def test_import_contentless_task_notification_still_suppressed() -> None:
    records = [_task_notification_record("<task-notification>ping</task-notification>")]
    assert convert_transcript_records("sess-1", records) == []


def _queue_enqueue(content: str, ts: str = "2026-04-29T15:47:12.000Z") -> dict:
    return {
        "type": "queue-operation",
        "operation": "enqueue",
        "timestamp": ts,
        "content": content,
    }


def test_import_queue_operation_task_notification_emits_system_note() -> None:
    content = (
        "<task-notification><task-id>q1</task-id>"
        '<summary>Agent "Queued" finished</summary><result>done</result>'
        "</task-notification>"
    )
    events = convert_transcript_records("sess-1", [_queue_enqueue(content)])
    assert len(events) == 1
    assert events[0].kind == EventKind.SYSTEM_NOTE
    assert events[0].metadata["method"] == "task_notification"
    assert events[0].metadata["task_notification"]["kind"] == "agent"


def test_import_enqueue_and_user_turn_of_same_notification_emit_once() -> None:
    content = (
        "<task-notification><task-id>q1</task-id>"
        '<summary>Agent "Queued" finished</summary><result>done</result>'
        "</task-notification>"
    )
    records = [_queue_enqueue(content), _task_notification_record(content)]
    events = convert_transcript_records("sess-1", records)
    assert len(events) == 1


def test_import_handback_attaches_to_task_notification() -> None:
    handback = _queue_enqueue(
        '<agent-message from="agent-x">\n'
        "[Subagent hand-back] preamble. The report follows:\n"
        "  Report line one.\n  Report line two.\n"
        "</agent-message>"
    )
    notif = _task_notification_record(
        "<task-notification><task-id>agent-x</task-id><status>completed</status>"
        '<summary>Agent "X" finished</summary>'
        "<result>This agent's report was delivered as a message.</result>"
        "</task-notification>"
    )
    events = convert_transcript_records("sess-1", [handback, notif])
    assert len(events) == 1
    payload = events[0].metadata["task_notification"]
    assert payload["result_preview"] == "Report line one.\nReport line two."


_PEER_ELEMENT = (
    '<cross-session-message from="uds:/run/cc/42.sock" from-name="peer-a" '
    'from-mode="prompting">\nPR is green.\n</cross-session-message>'
)


def _peer_user(element: str) -> dict:
    return {
        "type": "user",
        "timestamp": "2026-04-29T15:47:13.000Z",
        "origin": {"kind": "peer"},
        "isMeta": True,
        "message": {
            "content": "Another Claude session sent a message:\n"
            + element
            + "\n\nThis came from another Claude session."
        },
    }


def test_import_peer_message_is_a_message_task_card_and_dedupes() -> None:
    records = [
        _queue_enqueue(_PEER_ELEMENT),
        {"type": "queue-operation", "operation": "dequeue"},
        _peer_user(_PEER_ELEMENT),
    ]
    [event] = convert_transcript_records("sess-1", records)
    assert event.kind == EventKind.SYSTEM_NOTE
    # Stamped at arrival (the enqueue), not delivery.
    assert event.ts == datetime(2026, 4, 29, 15, 47, 12, tzinfo=UTC)
    payload = event.metadata["task_notification"]
    assert payload["kind"] == "message"
    assert payload["summary"] == "Message from peer-a"
    assert payload["result_preview"] == "PR is green."


def test_import_removed_and_user_only_peer_messages_each_emit_once() -> None:
    removed = {**_queue_enqueue(_PEER_ELEMENT), "operation": "remove"}
    records = [_queue_enqueue(_PEER_ELEMENT), removed, _peer_user(_PEER_ELEMENT)]
    events = convert_transcript_records("sess-1", records)
    assert [e.metadata["task_notification"]["kind"] for e in events] == [
        "message",
        "message",
    ]


def test_import_quoted_peer_element_stays_plain_human_text() -> None:
    quoting = "What is this?\n" + _PEER_ELEMENT
    record = {
        "type": "user",
        "timestamp": "2026-04-29T15:47:13.000Z",
        "message": {"content": quoting},
    }
    [event] = convert_transcript_records("sess-1", [record])
    assert event.kind == EventKind.USER_INPUT
    assert event.text == quoting


def test_import_peer_card_id_matches_live() -> None:
    enqueue = _queue_enqueue(_PEER_ELEMENT)
    [imported] = convert_transcript_records("sess-1", [enqueue])
    [live] = TranscriptNormalizer().process_record(enqueue)
    assert (
        imported.metadata["task_notification"]["id"]
        == live.metadata["task_notification"]["id"]
    )


def test_convert_transcript_records_preserves_source_timestamps() -> None:
    records = [_user_text("hello", ts="2026-01-01T00:00:00Z")]

    events = convert_transcript_records("sess-1", records)

    assert events[0].ts == datetime(2026, 1, 1, tzinfo=UTC)


def test_convert_transcript_records_marks_tool_error() -> None:
    records = [
        _assistant_tool_use("msg1", "tu1", "Bash", {"command": "false"}),
        _user_tool_result("tu1", "boom", is_error=True),
    ]

    events = convert_transcript_records("sess-1", records)

    result = events[1]
    assert result.kind == EventKind.TOOL_RESULT
    assert result.metadata["is_error"] is True


def test_convert_transcript_records_skips_non_chat_record_types() -> None:
    records = [
        {"type": "summary", "summary": "prior context"},
        {"type": "system", "subtype": "compact_boundary"},
        _assistant_text("msg1", "hi", stop_reason="end_turn"),
    ]

    events = convert_transcript_records("sess-1", records)

    assert [e.kind for e in events] == [EventKind.AGENT_OUTPUT]


def _assistant_thinking(
    record_uuid: str, msg_id: str, blocks: list[dict], ts: str
) -> dict:
    return {
        "type": "assistant",
        "uuid": record_uuid,
        "timestamp": ts,
        "message": {"id": msg_id, "content": blocks, "stop_reason": "tool_use"},
    }


def test_import_narration_emits_progress_with_source_timestamp() -> None:
    records = [
        _assistant_thinking(
            "rec-1",
            "msg1",
            [
                thinking_block("hidden", label=b"thinking"),
                thinking_block("Found two issues so far."),
            ],
            "2026-10-19T06:41:20.652Z",
        ),
        _assistant_tool_use("msg1", "tu1", "Bash", {"command": "ls"}),
    ]

    events = convert_transcript_records("sess-1", records)

    assert [e.kind for e in events] == [EventKind.AGENT_OUTPUT, EventKind.TOOL_CALL]
    progress = events[0]
    assert progress.text == "Found two issues so far."
    assert progress.ts == datetime(2026, 10, 19, 6, 41, 20, 652000, tzinfo=UTC)
    assert progress.metadata["method"] == "assistant.progress"
    assert progress.metadata["item_id"] == "claude-progress:rec-1:1"


def test_import_narration_matches_live_contract() -> None:
    record = _assistant_thinking(
        "rec-1", "msg1", [thinking_block("Checking.")], "2026-10-19T06:40:00Z"
    )

    [imported] = convert_transcript_records("sess-1", [record])
    [live] = TranscriptNormalizer().process_record(record)

    assert imported.text == live.text
    assert imported.metadata == live.metadata


def test_read_local_claude_transcript_reads_entire_file(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    thread_id = "11111111-1111-1111-1111-111111111111"
    project_dir = tmp_path / "claude" / "projects" / "-home-user-project"
    project_dir.mkdir(parents=True)
    transcript = project_dir / f"{thread_id}.jsonl"
    records = [_user_text(f"turn {i}") for i in range(250)]
    transcript.write_text(
        "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8"
    )

    read_records = read_local_claude_transcript(thread_id)

    # Longer than the 200-line cap `_read_thread_info` uses for metadata
    # sniffing — history import must not inherit that cap.
    assert len(read_records) == 250


def _assistant_with_usage(
    msg_id: str,
    model: str,
    usage: dict,
    text: str = "hi",
    ts: str = "2026-04-29T15:47:09.826Z",
) -> dict:
    return {
        "type": "assistant",
        "timestamp": ts,
        "message": {
            "id": msg_id,
            "model": model,
            "content": [{"type": "text", "text": text}],
            "stop_reason": "end_turn",
            "usage": usage,
        },
    }


def test_token_usage_records_from_history_threads_model_no_effort() -> None:
    records = [
        _assistant_with_usage(
            "msg1",
            "claude-sonnet-4-5",
            {"input_tokens": 10, "output_tokens": 5},
        )
    ]

    token_records = token_usage_records_from_history(records)

    assert len(token_records) == 1
    record = token_records[0]
    assert record.record_id == "msg1"
    assert record.model == "claude-sonnet-4-5"
    # A transcript never records reasoning effort per message — a replayed
    # turn always surfaces it as unknown rather than guessed.
    assert record.effort is None
    assert record.totals == {"input_tokens": 10, "output_tokens": 5}


def test_token_usage_records_from_history_records_configured_custom_model() -> None:
    # A custom transcript model id absent from the static table would drop as
    # unresolvable; the configured resolver records it instead of skipping it.
    records = [
        _assistant_with_usage(
            "msg1", "kimi-k3-0711", {"input_tokens": 10, "output_tokens": 5}
        )
    ]
    resolver = make_context_window_resolver(
        [],
        [BackendModelOption(id="kimi-k3-0711", label="Kimi K3", context_window="1m")],
    )

    token_records = token_usage_records_from_history(records, resolver)

    assert len(token_records) == 1
    assert token_records[0].model == "kimi-k3-0711"


def test_token_usage_records_from_history_skips_unresolvable_model() -> None:
    # Model not in the Claude catalogue — context window unknown, so the
    # snapshot gate (shared with the live path) drops it rather than guess.
    records = [
        _assistant_with_usage("msg1", "gpt-4", {"input_tokens": 10, "output_tokens": 5})
    ]

    assert token_usage_records_from_history(records) == []


def test_token_usage_records_from_history_skips_non_assistant_and_no_usage() -> None:
    records = [
        _user_text("hello"),
        {"type": "assistant", "message": {"id": "msg1", "model": "claude-sonnet-4-5"}},
    ]

    assert token_usage_records_from_history(records) == []


def test_token_usage_records_from_history_multiple_turns() -> None:
    records = [
        _assistant_with_usage(
            "msg1", "claude-sonnet-4-5", {"input_tokens": 10, "output_tokens": 5}
        ),
        _assistant_with_usage(
            "msg2", "claude-opus-4-8", {"input_tokens": 20, "output_tokens": 8}
        ),
    ]

    token_records = token_usage_records_from_history(records)

    assert [r.record_id for r in token_records] == ["msg1", "msg2"]
    assert [r.model for r in token_records] == ["claude-sonnet-4-5", "claude-opus-4-8"]


async def test_read_local_claude_history_converts_full_file(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    thread_id = "22222222-2222-2222-2222-222222222222"
    project_dir = tmp_path / "claude" / "projects" / "-home-user-project"
    project_dir.mkdir(parents=True)
    transcript = project_dir / f"{thread_id}.jsonl"
    records = [_user_text(f"turn {i}") for i in range(210)]
    transcript.write_text(
        "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8"
    )

    events = await read_local_claude_history("sess-1", thread_id)

    assert len(events) == 210
    assert all(event.kind == EventKind.USER_INPUT for event in events)


async def test_read_local_claude_token_usage_history_reads_full_file(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    thread_id = "33333333-3333-3333-3333-333333333333"
    project_dir = tmp_path / "claude" / "projects" / "-home-user-project"
    project_dir.mkdir(parents=True)
    transcript = project_dir / f"{thread_id}.jsonl"
    records = [
        _assistant_with_usage(
            "msg1", "claude-sonnet-4-5", {"input_tokens": 10, "output_tokens": 5}
        ),
        _assistant_with_usage(
            "msg2", "claude-opus-4-8", {"input_tokens": 20, "output_tokens": 8}
        ),
    ]
    transcript.write_text(
        "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8"
    )

    token_records = await read_local_claude_token_usage_history(thread_id)

    assert [r.record_id for r in token_records] == ["msg1", "msg2"]
    assert [r.model for r in token_records] == ["claude-sonnet-4-5", "claude-opus-4-8"]
    assert all(r.effort is None for r in token_records)


def test_convert_transcript_records_marks_background_launches_and_stops() -> None:
    launched = _user_tool_result("tu1", "launched")
    launched["toolUseResult"] = {
        "isAsync": True,
        "status": "async_launched",
        "agentId": "a0000000000000abc",
    }
    started = _user_tool_result("tu2", "started")
    started["toolUseResult"] = {"backgroundTaskId": "b0000abcd", "stdout": ""}
    stopped = _user_tool_result("tu3", "stopped")
    stopped["toolUseResult"] = {"task_id": "b0000abcd", "task_type": "local_bash"}
    finished = _user_tool_result("tu4", "done")
    finished["toolUseResult"] = {"status": "completed"}

    events = convert_transcript_records(
        "sess-1", [launched, started, stopped, finished]
    )

    task_keys = ("result_deferred", "background_task_id", "stopped_task_id")
    assert [
        {k: e.metadata[k] for k in task_keys if k in e.metadata} for e in events
    ] == [
        {"result_deferred": True, "background_task_id": "a0000000000000abc"},
        {"background_task_id": "b0000abcd"},
        {"stopped_task_id": "b0000abcd"},
        {},
    ]
