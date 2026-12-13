"""Historical transcript -> EventRecord conversion for thread-history import.

Feeds the ``reader`` callable ``runtime.seed_thread_history`` expects for both
the claude_code (direct SDK) and claude_tty transports, which persist and
resume the same on-disk ``~/.claude/projects/<enc-cwd>/<uuid>.jsonl``
transcript. Reuses the pure block helpers from ``normalize.py`` so seeded
events carry metadata shaped like the live normalizers' output
(``item_id``/``tool_use_id``/``tool_name``) — what ``parseEvent`` /
``TranscriptCard`` on the frontend key off of to render and pair
tool_call/tool_result cards.

Each event carries the status the live claude_tty path records for it (a user
message imports as ``running``), and an interrupt marker becomes the same note.
Not imported: the live path's other turn-end notes (turn complete, compaction,
command output) and the statuses it sets without an event, such as the one a
dismissed question's marker sets.

Unlike the live normalizers (``adapter.py``'s ``_handle_user`` and
``claude_tty/normalize.py``'s ``_process_user``), which intentionally skip
plain user text because it is already recorded at the input boundary
(``runtime._record_user_event``), historical replay has no such live input
boundary: user turns are reconstructed here or they vanish from the imported
transcript entirely.
"""

import asyncio
import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from waypoint.backends.claude_code.adapter import (
    _context_usage_snapshot_from_message,
    claude_token_usage_record,
)
from waypoint.backends.claude_code.models import (
    ClaudeContextWindowResolver,
    claude_context_window_for_model,
)
from waypoint.backends.claude_code.normalize import (
    ShellCalls,
    build_peer_message_metadata,
    build_task_notification_metadata,
    call_summary,
    claim_peer_message,
    classify_injected_user_turn,
    iter_content_blocks,
    parse_peer_message,
    parse_task_notification,
    progress_event_metadata,
    starts_with_peer_element,
    stringify_tool_result,
    task_notification_dedup_key,
    task_result_metadata,
    visible_progress_text,
)
from waypoint.backends.claude_code.threads import (
    parse_iso_timestamp,
    read_local_claude_transcript,
)
from waypoint.backends.claude_code.turn_boundaries import (
    TurnAbortTracker,
    delivery_status,
    is_interrupt_marker,
    is_user_rejection,
    turn_end_metadata,
)
from waypoint.backends.events import set_summary
from waypoint.questions import ASK_USER_QUESTION_TOOL
from waypoint.schemas import EventKind, EventRecord, SessionStatus, TokenUsageRecord


async def read_local_claude_history(
    session_id: str, thread_id: str
) -> list[EventRecord]:
    """Read and convert a local Claude transcript for thread-history import."""
    records = await asyncio.to_thread(read_local_claude_transcript, thread_id)
    return convert_transcript_records(session_id, records)


async def read_local_claude_token_usage_history(
    thread_id: str,
    context_window_resolver: ClaudeContextWindowResolver = (
        claude_context_window_for_model
    ),
) -> list[TokenUsageRecord]:
    """Read a local Claude transcript's per-turn ledger rows for thread-history import."""
    records = await asyncio.to_thread(read_local_claude_transcript, thread_id)
    return token_usage_records_from_history(records, context_window_resolver)


def convert_transcript_records(
    session_id: str, records: list[dict[str, Any]]
) -> list[EventRecord]:
    """Convert ordered raw transcript records into ordered EventRecords.

    ``assistant`` text, tool_use and progress-update records, ``user`` text,
    tool_result and interrupt-marker records, and task notifications and peer
    messages produce events. Other record types (system notes, compact
    boundaries, summaries) carry no chat content worth replaying and are
    dropped.
    """
    events: list[EventRecord] = []
    last_ts = datetime.now(UTC)
    state = _ImportState()
    for record in records:
        ts = _record_timestamp(record) or last_ts
        last_ts = ts
        rec_type = record.get("type")
        if rec_type == "assistant":
            events.extend(_convert_assistant(session_id, record, ts, state))
        elif rec_type == "user":
            events.extend(_convert_user(session_id, record, ts, state))
        elif rec_type == "queue-operation":
            events.extend(_convert_queue_operation(session_id, record, ts, state))
    return events


@dataclass
class _ImportState:
    # Content keys of task notifications already emitted: a mid-turn notification
    # is recorded as a queue-operation enqueue and (when flushed at an idle
    # boundary) again as a user turn, so surface each notification once.
    seen_task_notification_keys: set[str] = field(default_factory=set)
    # Subagent hand-back report bodies, keyed by sender id, awaiting the matching
    # "Agent … finished" task notification that follows.
    pending_handback: dict[str, str] = field(default_factory=dict)
    queued_peer_messages: Counter[str] = field(default_factory=Counter)
    abort: TurnAbortTracker = field(default_factory=TurnAbortTracker)
    question_ids: set[str] = field(default_factory=set)
    shell_calls: ShellCalls = field(default_factory=ShellCalls)


def token_usage_records_from_history(
    records: list[dict[str, Any]],
    context_window_resolver: ClaudeContextWindowResolver = (
        claude_context_window_for_model
    ),
) -> list[TokenUsageRecord]:
    """Per-turn ledger rows recoverable from a replayed Claude transcript.

    Only ``assistant`` records carrying a usable ``usage`` block and a model
    resolvable to a known context window produce a record (mirroring the live
    normalizers' snapshot gate). ``effort`` is never recoverable from a
    transcript record — it is a launch-time CLI flag with no per-message
    trace — so imported turns always surface it as ``None`` rather than a
    guess.
    """
    out: list[TokenUsageRecord] = []
    for record in records:
        if record.get("type") != "assistant":
            continue
        message: dict[str, Any] = record.get("message") or {}
        model = str(message.get("model") or "") or None
        usage: dict[str, Any] = message.get("usage") or {}
        snapshot = _context_usage_snapshot_from_message(
            model, usage, context_window_resolver
        )
        if snapshot is None:
            continue
        record_id = str(message.get("id") or record.get("uuid") or "")
        token_record = claude_token_usage_record(record_id, snapshot, model=model)
        if token_record is not None:
            out.append(token_record)
    return out


def _convert_assistant(
    session_id: str, record: dict[str, Any], ts: datetime, state: _ImportState
) -> list[EventRecord]:
    message: dict[str, Any] = record.get("message") or {}
    message_id = str(message.get("id") or "")
    events: list[EventRecord] = []
    for ordinal, block in enumerate(iter_content_blocks(message.get("content"))):
        block_type = block.get("type")
        if block_type == "text":
            text = str(block.get("text") or "")
            if not text:
                continue
            events.append(
                _event(
                    session_id,
                    ts,
                    EventKind.AGENT_OUTPUT,
                    text,
                    {
                        "method": "assistant.text",
                        "item_id": message_id,
                        "payload": block,
                    },
                )
            )
        elif block_type == "tool_use":
            tool_use_id = str(block.get("id") or "")
            tool_name = str(block.get("name") or "tool")
            input_text = json.dumps(block.get("input") or {}, indent=2)
            status = SessionStatus.RUNNING
            if tool_name == ASK_USER_QUESTION_TOOL:
                state.question_ids.add(tool_use_id)
                status = SessionStatus.WAITING_INPUT
            metadata: dict[str, Any] = {
                "method": "assistant.tool_use",
                "item_id": tool_use_id,
                "tool_name": tool_name,
                "tool_use_id": tool_use_id,
                "payload": block,
            }
            set_summary(metadata, call_summary(tool_name, block.get("input")))
            events.append(
                _event(
                    session_id,
                    ts,
                    EventKind.TOOL_CALL,
                    f"{tool_name}\n{input_text}",
                    metadata,
                    status,
                )
            )
        elif (progress := visible_progress_text(block)) is not None:
            events.append(
                _event(
                    session_id,
                    ts,
                    EventKind.AGENT_OUTPUT,
                    progress,
                    progress_event_metadata(record, ordinal),
                )
            )
        # Hidden thinking and other block types render no card live either.
    return events


def _task_notification_event(
    session_id: str,
    content: str,
    record_uuid: str | None,
    ts: datetime,
    state: _ImportState,
    status: SessionStatus | None,
) -> list[EventRecord]:
    parsed = parse_task_notification(content)
    if parsed is None:
        return []
    key = task_notification_dedup_key(content)
    if key in state.seen_task_notification_keys:
        return []
    state.seen_task_notification_keys.add(key)
    if parsed.task_id in state.pending_handback:
        # The Agent's own result is only a "delivered as a message" placeholder;
        # swap in the buffered hand-back report so the card carries it.
        parsed.result = state.pending_handback.pop(parsed.task_id)
    text, metadata = build_task_notification_metadata(
        parsed,
        record_uuid=record_uuid,
        allow_output_capture=False,
        capture_enabled=False,
        ts=ts,
    )
    return [_event(session_id, ts, EventKind.SYSTEM_NOTE, text, metadata, status)]


def _peer_message_event(
    session_id: str,
    content: str,
    operation: str,
    record_uuid: str | None,
    ts: datetime,
    state: _ImportState,
    status: SessionStatus | None,
) -> list[EventRecord]:
    """Mirror of the live normalizer's peer path, minus the status-only updates."""
    parsed = parse_peer_message(content)
    if parsed is None:
        return []
    if parsed.is_handback:
        state.pending_handback[parsed.sender_address] = parsed.body
        return []
    if not claim_peer_message(state.queued_peer_messages, parsed.dedup_key, operation):
        return []
    text, metadata = build_peer_message_metadata(
        parsed,
        record_uuid=record_uuid,
        allow_output_capture=False,
        capture_enabled=False,
        ts=ts,
    )
    return [_event(session_id, ts, EventKind.SYSTEM_NOTE, text, metadata, status)]


def _convert_queue_operation(
    session_id: str, record: dict[str, Any], ts: datetime, state: _ImportState
) -> list[EventRecord]:
    # A task notification's ``remove`` echo is ignored; a peer message's is matched
    # to its ``enqueue``.
    operation = record.get("operation")
    content = record.get("content")
    if operation not in ("enqueue", "remove") or not isinstance(content, str):
        return []
    # A queued record is not delivered yet, so it sets no status.
    if starts_with_peer_element(content):
        return _peer_message_event(
            session_id, content, operation, record.get("uuid"), ts, state, None
        )
    if operation != "enqueue" or "<task-notification>" not in content:
        return []
    return _task_notification_event(
        session_id, content, record.get("uuid"), ts, state, None
    )


def _convert_user(
    session_id: str, record: dict[str, Any], ts: datetime, state: _ImportState
) -> list[EventRecord]:
    message: dict[str, Any] = record.get("message") or {}
    content = message.get("content")
    if shell := state.shell_calls.record_events(record):
        return [
            _event(session_id, ts, kind, text, meta, None) for kind, text, meta in shell
        ]
    injected = classify_injected_user_turn(record, content)
    if injected == "task_notification" and isinstance(content, str):
        return _task_notification_event(
            session_id, content, record.get("uuid"), ts, state, delivery_status(record)
        )
    if injected == "peer_message" and isinstance(content, str):
        return _peer_message_event(
            session_id,
            content,
            "user",
            record.get("uuid"),
            ts,
            state,
            delivery_status(record),
        )
    if injected == "continuation":
        return []
    if is_interrupt_marker(content):
        return _interrupt_events(session_id, ts, state)
    blocks = iter_content_blocks(content)
    tool_result_blocks = [b for b in blocks if b.get("type") == "tool_result"]
    if tool_result_blocks:
        # A tool_result record never mixes in genuine human text (the CLI
        # only echoes the tool verdict here), matching the live normalizers'
        # assumption in ``_handle_user``/``_process_user``.
        return [
            _tool_result_event(session_id, record, block, ts, state)
            for block in tool_result_blocks
        ]
    text = "\n".join(
        str(block.get("text") or "")
        for block in blocks
        if block.get("type") == "text" and block.get("text")
    ).strip()
    if not text:
        return []
    return [
        _event(
            session_id,
            ts,
            EventKind.USER_INPUT,
            text,
            {"method": "user.text", "submit": True, "imported": True},
        )
    ]


def _tool_result_event(
    session_id: str,
    record: dict[str, Any],
    block: dict[str, Any],
    ts: datetime,
    state: _ImportState,
) -> EventRecord:
    tool_use_id = str(block.get("tool_use_id") or "")
    status = SessionStatus.RUNNING
    if is_user_rejection(record):
        if tool_use_id in state.question_ids:
            # The live path ends the turn on a dismissed question.
            state.abort.question_dismissed()
            status = SessionStatus.IDLE
        else:
            state.abort.rejected(record)
    return _event(
        session_id,
        ts,
        EventKind.TOOL_RESULT,
        stringify_tool_result(block.get("content")),
        {
            "method": "user.tool_result",
            "item_id": tool_use_id,
            "tool_use_id": tool_use_id,
            "is_error": bool(block.get("is_error")),
            "payload": block,
            **task_result_metadata(record.get("toolUseResult")),
        },
        status,
    )


def _interrupt_events(
    session_id: str, ts: datetime, state: _ImportState
) -> list[EventRecord]:
    if (resolution := state.abort.resolve()) is None:
        return []
    note, stop_reason = resolution
    return [
        _event(
            session_id,
            ts,
            EventKind.SYSTEM_NOTE,
            note,
            turn_end_metadata(stop_reason),
            SessionStatus.IDLE,
        )
    ]


def _event(
    session_id: str,
    ts: datetime,
    kind: EventKind,
    text: str,
    metadata: dict[str, Any],
    status: SessionStatus | None = SessionStatus.RUNNING,
) -> EventRecord:
    # Metadata builders may preset ``status``; only the argument counts.
    metadata = {key: value for key, value in metadata.items() if key != "status"}
    if status is not None:
        metadata["status"] = status
    return EventRecord(
        session_id=session_id,
        ts=ts,
        kind=kind,
        text=text,
        metadata=metadata,
        sequence=0,  # storage.seed_events reassigns sequences from list order.
    )


def _record_timestamp(record: dict[str, Any]) -> datetime | None:
    raw = record.get("timestamp")
    return parse_iso_timestamp(raw) if isinstance(raw, str) else None
