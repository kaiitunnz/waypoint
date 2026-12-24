"""Unit tests for TranscriptTailer context-usage publishing."""

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from claude_tty_transcripts import FedSource, NoTranscriptTree
from waypoint.backends.claude_tty.byte_source import TranscriptRead, transcript_path
from waypoint.backends.claude_tty.tailer import TranscriptTailer
from waypoint.schemas import EventKind, SessionRecord, SessionSource, SessionStatus


def test_transcript_path_honors_config_dir() -> None:
    # Regression: a profile-scoped claude_tty session writes its transcript
    # under its CLAUDE_CONFIG_DIR; the tailer must resolve the same path, or it
    # reads the default ~/.claude, sees no records, and the session hangs in
    # "running" while the pane shows real output.
    uuid = "00000000-0000-0000-0000-000000000001"
    default = transcript_path("/repo/app", uuid)
    scoped = transcript_path("/repo/app", uuid, "/home/me/.claude-work")
    assert scoped != default
    assert str(scoped).startswith("/home/me/.claude-work/projects/")
    assert scoped.name == f"{uuid}.jsonl"


def _make_session(
    session_id: str = "sess-1",
    resolved_model: str | None = None,
    effort: str | None = None,
    model: str | None = None,
) -> SessionRecord:
    now = datetime.now(UTC)
    return SessionRecord(
        id=session_id,
        backend="claude_tty",
        source=SessionSource.MANAGED,
        transport="claude_tty",
        title="test",
        cwd="/tmp",
        status=SessionStatus.IDLE,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/tmp/raw.log",
        structured_log_path="/tmp/structured.log",
        model=model,
        resolved_model=resolved_model,
        effort=effort,
        transport_state={
            "tmux_session": session_id,
            "tmux_window": "0",
            "tmux_pane": "%0",
            "thread_id": "thread-1",
        },
    )


def _make_runtime(session: SessionRecord) -> MagicMock:
    runtime = MagicMock()
    runtime.storage.get_session.return_value = session
    runtime._emit_adapter_event = AsyncMock()
    runtime.update_session_fields = AsyncMock()
    runtime.publish_token_usage_record = AsyncMock()
    runtime._record_system_event = AsyncMock()
    return runtime


def _context_usage_calls(runtime: MagicMock) -> list:
    """update_session_fields calls that publish a context-usage snapshot (model
    observation also writes through it)."""
    return [
        call
        for call in runtime.update_session_fields.call_args_list
        if "context_usage" in call.kwargs
    ]


def _make_tailer(
    runtime: MagicMock, session_id: str = "sess-1"
) -> tuple[TranscriptTailer, FedSource]:
    plugin = MagicMock()
    source = FedSource()
    tailer = TranscriptTailer(
        session_id=session_id,
        source=source,
        runtime=runtime,
        plugin=plugin,
    )
    return tailer, source


def _jsonl(*records: dict) -> bytes:
    return b"\n".join(json.dumps(r).encode() for r in records) + b"\n"


def _assistant_record(
    message_id: str = "msg_1",
    model: str = "claude-sonnet-4-5",
    usage: dict | None = None,
    stop_reason: str = "end_turn",
) -> dict:
    return {
        "type": "assistant",
        "message": {
            "id": message_id,
            "model": model,
            "content": [{"type": "text", "text": "hello"}],
            "stop_reason": stop_reason,
            "usage": usage or {"input_tokens": 10, "output_tokens": 5},
        },
    }


@pytest.mark.asyncio
async def test_drain_publishes_context_usage_on_assistant_record() -> None:
    session = _make_session()
    runtime = _make_runtime(session)
    tailer, source = _make_tailer(runtime)

    record = _assistant_record(
        usage={"input_tokens": 15, "cache_read_input_tokens": 4, "output_tokens": 6}
    )
    source.feed(_jsonl(record))
    await tailer._drain()

    assert len(_context_usage_calls(runtime)) == 1
    call_kwargs = _context_usage_calls(runtime)[-1]
    assert call_kwargs.args[0] == "sess-1"
    snapshot = call_kwargs.kwargs["context_usage"]
    # input_tokens(15) + cache_read_input_tokens(4) = 19 used tokens
    assert snapshot.used_tokens == 19
    assert snapshot.context_window_tokens == 200_000
    assert snapshot.source == "claude_code"


@pytest.mark.asyncio
async def test_drain_publishes_token_record_with_resolved_model_and_effort() -> None:
    session = _make_session(resolved_model="claude-sonnet-4-5", effort="high")
    runtime = _make_runtime(session)
    tailer, source = _make_tailer(runtime)

    record = _assistant_record(
        usage={"input_tokens": 15, "cache_read_input_tokens": 4, "output_tokens": 6}
    )
    source.feed(_jsonl(record))
    await tailer._drain()

    runtime.publish_token_usage_record.assert_called_once()
    published = runtime.publish_token_usage_record.call_args.args[1]
    assert published.model == "claude-sonnet-4-5"
    assert published.effort == "high"


@pytest.mark.asyncio
async def test_token_record_prefers_message_model_over_stale_session_model() -> None:
    # The session's resolved_model reflects the *latest* turn, not necessarily
    # this one — a transcript replayed from offset 0 after a resume must not
    # have every earlier turn rewritten onto the current model.
    session = _make_session(resolved_model="claude-opus-4-8", effort="high")
    runtime = _make_runtime(session)
    tailer, source = _make_tailer(runtime)

    record = _assistant_record(
        model="claude-sonnet-4-5",
        usage={"input_tokens": 10, "output_tokens": 5},
    )
    source.feed(_jsonl(record))
    await tailer._drain()

    published = runtime.publish_token_usage_record.call_args.args[1]
    assert published.model == "claude-sonnet-4-5"


@pytest.mark.asyncio
async def test_drain_dedupes_unchanged_context_usage() -> None:
    session = _make_session()
    runtime = _make_runtime(session)
    tailer, source = _make_tailer(runtime)

    usage = {"input_tokens": 10, "output_tokens": 5}
    record1 = _assistant_record(message_id="msg_1", usage=usage)
    record2 = _assistant_record(message_id="msg_2", usage=usage)
    source.feed(_jsonl(record1, record2))
    await tailer._drain()

    # Same (used_tokens, context_window_tokens) — only one publish
    assert len(_context_usage_calls(runtime)) == 1


@pytest.mark.asyncio
async def test_drain_publishes_again_when_usage_changes() -> None:
    session = _make_session()
    runtime = _make_runtime(session)
    tailer, source = _make_tailer(runtime)

    record1 = _assistant_record(
        message_id="msg_1", usage={"input_tokens": 10, "output_tokens": 5}
    )
    source.feed(_jsonl(record1))
    await tailer._drain()

    assert len(_context_usage_calls(runtime)) == 1
    first_used = _context_usage_calls(runtime)[-1].kwargs["context_usage"].used_tokens

    record2 = _assistant_record(
        message_id="msg_2", usage={"input_tokens": 20, "output_tokens": 8}
    )
    source.feed(_jsonl(record2))
    await tailer._drain()

    assert len(_context_usage_calls(runtime)) == 2
    second_used = _context_usage_calls(runtime)[-1].kwargs["context_usage"].used_tokens
    assert second_used > first_used


class _ScriptedSource(NoTranscriptTree):
    """Returns a queued list of reads, then unobserved."""

    def __init__(self, reads: list[TranscriptRead]) -> None:
        self._reads = list(reads)

    def read_from(
        self, offset: int, *, metadata_only: bool = False, force: bool = False
    ) -> TranscriptRead:
        if self._reads:
            return self._reads.pop(0)
        return TranscriptRead(observed=False)


@pytest.mark.asyncio
async def test_partial_record_carries_across_reads() -> None:
    session = _make_session()
    runtime = _make_runtime(session)
    plugin = MagicMock()
    full = _jsonl(_assistant_record())
    mid = len(full) // 2
    source = _ScriptedSource(
        [
            TranscriptRead(observed=True, data=full[:mid], size=mid, identity=(1, 1)),
            TranscriptRead(
                observed=True, data=full[mid:], size=len(full), identity=(1, 1)
            ),
        ]
    )
    tailer = TranscriptTailer(
        session_id="sess-1", source=source, runtime=runtime, plugin=plugin
    )
    await tailer._drain()  # first half: incomplete record, no emit
    assert len(_context_usage_calls(runtime)) == 0
    await tailer._drain()  # second half completes the record
    assert len(_context_usage_calls(runtime)) == 1


@pytest.mark.asyncio
async def test_start_at_end_skips_history_then_emits_append() -> None:
    session = _make_session()
    runtime = _make_runtime(session)
    plugin = MagicMock()
    history = _jsonl(_assistant_record(message_id="old"))
    append = _jsonl(_assistant_record(message_id="new"))
    source = _ScriptedSource(
        [
            # prime: start-at-end fetches metadata only; body (if any) discarded
            TranscriptRead(
                observed=True, data=history, size=len(history), identity=(1, 1)
            ),
            # the tail, scanned for an earlier move
            TranscriptRead(
                observed=True, data=history, size=len(history), identity=(1, 1)
            ),
            TranscriptRead(
                observed=True,
                data=append,
                size=len(history) + len(append),
                identity=(1, 1),
            ),
        ]
    )
    tailer = TranscriptTailer(
        session_id="sess-1",
        source=source,
        runtime=runtime,
        plugin=plugin,
        start_at_end=True,
    )
    await tailer._drain()  # prime: no historical replay
    assert len(_context_usage_calls(runtime)) == 0
    await tailer._drain()  # append emitted once
    assert len(_context_usage_calls(runtime)) == 1


@pytest.mark.asyncio
async def test_truncation_records_note_and_skips_replay() -> None:
    session = _make_session()
    runtime = _make_runtime(session)
    plugin = MagicMock()
    first = _jsonl(_assistant_record(message_id="a"))
    source = _ScriptedSource(
        [
            TranscriptRead(observed=True, data=first, size=len(first), identity=(1, 1)),
            # file shrank below the cursor: truncation
            TranscriptRead(observed=True, data=b"", size=3, identity=(1, 1)),
        ]
    )
    tailer = TranscriptTailer(
        session_id="sess-1", source=source, runtime=runtime, plugin=plugin
    )
    await tailer._drain()
    assert len(_context_usage_calls(runtime)) == 1
    await tailer._drain()
    runtime._record_system_event.assert_awaited_once()
    # no re-parse: still exactly one context-usage publish
    assert len(_context_usage_calls(runtime)) == 1
    assert tailer._fetch_offset == 3


@pytest.mark.asyncio
async def test_replacement_identity_change_skips_replay() -> None:
    session = _make_session()
    runtime = _make_runtime(session)
    plugin = MagicMock()
    first = _jsonl(_assistant_record(message_id="a"))
    source = _ScriptedSource(
        [
            TranscriptRead(observed=True, data=first, size=len(first), identity=(1, 1)),
            # new inode → replacement; a fresh full transcript must not replay
            TranscriptRead(
                observed=True,
                data=_jsonl(_assistant_record(message_id="b")),
                size=999,
                identity=(2, 2),
            ),
        ]
    )
    tailer = TranscriptTailer(
        session_id="sess-1", source=source, runtime=runtime, plugin=plugin
    )
    await tailer._drain()
    assert len(_context_usage_calls(runtime)) == 1
    await tailer._drain()
    runtime._record_system_event.assert_awaited_once()
    assert len(_context_usage_calls(runtime)) == 1
    assert tailer._fetch_offset == 999


# ── model observation ───────────────────────────────────────────────────────


def _model_change_events(runtime: MagicMock) -> list[dict]:
    return [
        call.args[3]
        for call in runtime._emit_adapter_event.call_args_list
        if call.args[3].get("method") == "model.change"
    ]


def _resolved_model_updates(runtime: MagicMock) -> list[dict]:
    return [
        call.kwargs
        for call in runtime.update_session_fields.call_args_list
        if "resolved_model" in call.kwargs
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("family", ["opus", "sonnet"])
@pytest.mark.parametrize("suffix", ["", "[1m]"])
async def test_56_reply_keeps_the_selection_and_reads_1m(
    family: str, suffix: str
) -> None:
    session = _make_session(model=f"{family}{suffix}")
    runtime = _make_runtime(session)
    tailer, source = _make_tailer(runtime)

    source.feed(_jsonl(_assistant_record(model=f"claude-{family}-5-6")))
    await tailer._drain()

    updates = _resolved_model_updates(runtime)
    assert [update["resolved_model"] for update in updates] == [family]
    assert "model" not in updates[0]
    assert _model_change_events(runtime) == []
    usage = _context_usage_calls(runtime)[-1].kwargs["context_usage"]
    assert usage.context_window_tokens == 1_000_000


@pytest.mark.asyncio
async def test_dated_haiku_reply_keeps_the_pin_and_its_window() -> None:
    session = _make_session(model="claude-haiku-4-5")
    runtime = _make_runtime(session)
    tailer, source = _make_tailer(runtime)

    source.feed(_jsonl(_assistant_record(model="claude-haiku-4-5-20251001")))
    await tailer._drain()

    updates = _resolved_model_updates(runtime)
    assert [update["resolved_model"] for update in updates] == ["claude-haiku-4-5"]
    assert "model" not in updates[0]
    assert _model_change_events(runtime) == []
    usage = _context_usage_calls(runtime)[-1].kwargs["context_usage"]
    assert usage.context_window_tokens == 200_000


@pytest.mark.asyncio
async def test_observe_initial_mismatch_adopts_and_notifies() -> None:
    session = _make_session(model="opus")
    runtime = _make_runtime(session)
    tailer, source = _make_tailer(runtime)

    source.feed(_jsonl(_assistant_record(model="claude-sonnet-5-6")))
    await tailer._drain()

    updates = _resolved_model_updates(runtime)
    assert updates[0]["resolved_model"] == "sonnet"
    assert updates[0]["model"] == "sonnet"
    events = _model_change_events(runtime)
    assert len(events) == 1
    assert events[0]["reason"] == "initial_mismatch"
    assert events[0]["current_model"] == "sonnet"
    assert events[0]["previous_model"] is None


@pytest.mark.asyncio
async def test_observe_mid_session_switch_emits_divider() -> None:
    session = _make_session(model="opus")
    runtime = _make_runtime(session)
    tailer, source = _make_tailer(runtime)

    source.feed(_jsonl(_assistant_record(message_id="msg_1", model="claude-opus-5-6")))
    await tailer._drain()
    source.feed(
        _jsonl(_assistant_record(message_id="msg_2", model="claude-sonnet-5-6"))
    )
    await tailer._drain()

    events = _model_change_events(runtime)
    assert len(events) == 1
    assert events[0]["reason"] == "switch"
    assert events[0]["previous_model"] == "opus"
    assert events[0]["current_model"] == "sonnet"


@pytest.mark.asyncio
async def test_observe_skips_synthetic_record() -> None:
    session = _make_session(model="opus")
    runtime = _make_runtime(session)
    tailer, source = _make_tailer(runtime)

    source.feed(_jsonl(_assistant_record(model="<synthetic>")))
    await tailer._drain()

    assert _model_change_events(runtime) == []
    assert _resolved_model_updates(runtime) == []


@pytest.mark.asyncio
async def test_observe_dedups_same_message_id() -> None:
    session = _make_session(model="opus")
    runtime = _make_runtime(session)
    tailer, source = _make_tailer(runtime)

    record = _assistant_record(message_id="msg_1", model="claude-sonnet-5-6")
    source.feed(_jsonl(record))
    await tailer._drain()
    source.feed(_jsonl(record))
    await tailer._drain()

    # The repeated same-id record must not re-observe or re-notify.
    assert len(_model_change_events(runtime)) == 1
    assert len(_resolved_model_updates(runtime)) == 1


@pytest.mark.asyncio
async def test_observe_skips_plan_switching_selection() -> None:
    session = _make_session(model="opusplan")
    runtime = _make_runtime(session)
    tailer, source = _make_tailer(runtime)

    source.feed(_jsonl(_assistant_record(model="claude-sonnet-5-6")))
    await tailer._drain()

    assert _model_change_events(runtime) == []
    assert _resolved_model_updates(runtime) == []


@pytest.mark.asyncio
async def test_the_model_change_note_keeps_the_status() -> None:
    session = _make_session(model="opus")
    session.status = SessionStatus.RUNNING
    runtime = _make_runtime(session)
    tailer, source = _make_tailer(runtime)

    source.feed(_jsonl(_assistant_record(model="claude-sonnet-5-6")))
    await tailer._drain()

    change_call = next(
        call
        for call in runtime._emit_adapter_event.call_args_list
        if call.args[3].get("method") == "model.change"
    )
    assert change_call.args[4] is None


async def test_queued_notification_keeps_status_until_delivered() -> None:
    session = _make_session()
    runtime = _make_runtime(session)
    tailer, source = _make_tailer(runtime)
    notification = (
        "<task-notification><task-id>q1</task-id>"
        '<summary>Agent "Queued" finished</summary><result>done</result>'
        "</task-notification>"
    )

    source.feed(
        _jsonl(
            {"type": "queue-operation", "operation": "enqueue", "content": notification}
        )
    )
    await tailer._drain()
    source.feed(
        _jsonl(
            {
                "type": "user",
                "uuid": "u1",
                "origin": {"kind": "task-notification"},
                "message": {"content": notification},
            }
        )
    )
    await tailer._drain()

    note = runtime._emit_adapter_event.await_args_list[0].args
    assert note[1] is EventKind.SYSTEM_NOTE
    assert note[4] is None
    assert runtime._emit_adapter_event.await_count == 1
    runtime.update_session_fields.assert_awaited_once_with(
        "sess-1", status=SessionStatus.RUNNING
    )


async def test_queued_peer_message_shows_on_enqueue_and_runs_on_delivery() -> None:
    session = _make_session()
    runtime = _make_runtime(session)
    tailer, source = _make_tailer(runtime)
    element = (
        '<cross-session-message from="uds:/x.sock" from-name="peer-a">\n'
        "Please re-verify.\n"
        "</cross-session-message>"
    )

    source.feed(
        _jsonl({"type": "queue-operation", "operation": "enqueue", "content": element})
    )
    await tailer._drain()
    source.feed(
        _jsonl(
            {
                "type": "user",
                "origin": {"kind": "peer"},
                "message": {
                    "content": "Another Claude session sent a message:\n"
                    + element
                    + "\n\nThis came from another Claude session."
                },
            }
        )
    )
    await tailer._drain()

    message = runtime._emit_adapter_event.await_args_list[0].args
    assert message[1] is EventKind.SYSTEM_NOTE
    assert message[3]["task_notification"]["kind"] == "message"
    assert message[3]["task_notification"]["result_preview"] == "Please re-verify."
    assert message[4] is None
    assert runtime._emit_adapter_event.await_count == 1
    runtime.update_session_fields.assert_awaited_once_with(
        "sess-1", status=SessionStatus.RUNNING
    )


@pytest.mark.asyncio
async def test_drain_reports_a_prompt_the_tui_took_from_its_input() -> None:
    runtime = _make_runtime(_make_session())
    tailer, source = _make_tailer(runtime)
    typed = {
        "type": "user",
        "origin": {"kind": "human"},
        "timestamp": "2026-01-02T03:04:05.000Z",
        "message": {"role": "user", "content": "start the build"},
    }

    source.feed(_jsonl(typed))
    await tailer._drain()

    [report] = runtime.held.drop_submitted.call_args_list
    session_id, submitted_at, matches = report.args
    assert session_id == "sess-1"
    assert submitted_at == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert matches("start the build")


def _fallback_record(
    original: str | None = "claude-sonnet-5-6",
    fallback: str | None = "claude-opus-5-6",
    *,
    camel: bool = False,
) -> dict:
    record: dict = {"type": "system", "subtype": "model_refusal_fallback"}
    if camel:
        if original is not None:
            record["originalModel"] = original
        if fallback is not None:
            record["fallbackModel"] = fallback
    else:
        if original is not None:
            record["original_model"] = original
        if fallback is not None:
            record["fallback_model"] = fallback
    return record


def _fallback_state(runtime: MagicMock) -> dict | None:
    for call in reversed(runtime.update_session_fields.call_args_list):
        state = call.kwargs.get("transport_state")
        if state is not None:
            return state.get("safeguard_fallback")
    return None


@pytest.mark.asyncio
@pytest.mark.parametrize("camel", [False, True])
async def test_fallback_record_keeps_chosen_model(camel: bool) -> None:
    session = _make_session(model="sonnet")
    runtime = _make_runtime(session)
    tailer, source = _make_tailer(runtime)

    source.feed(_jsonl(_fallback_record(camel=camel)))
    await tailer._drain()

    state = _fallback_state(runtime)
    assert state is not None
    assert state["original"] == "sonnet"
    assert state["fallback"] == "opus"
    assert state["attempts"] == 1
    assert state["next_try_at"] is not None
    assert not any(
        "model" in c.kwargs for c in runtime.update_session_fields.call_args_list
    )
    notes = [c.args[1] for c in runtime._record_system_event.call_args_list]
    assert any("sonnet" in n and "opus" in n for n in notes)


@pytest.mark.asyncio
async def test_second_fallback_keeps_first_chosen_model() -> None:
    session = _make_session(model="opus")
    session.transport_state["safeguard_fallback"] = {
        "original": "opus",
        "fallback": "claude-opus-5",
        "attempts": 1,
    }
    runtime = _make_runtime(session)
    tailer, source = _make_tailer(runtime)

    source.feed(_jsonl(_fallback_record("claude-opus-5", "claude-opus-4-8")))
    await tailer._drain()

    state = _fallback_state(runtime)
    assert state is not None
    assert state["original"] == "opus"
    assert state["fallback"] == "claude-opus-4-8"


@pytest.mark.asyncio
async def test_fallback_reply_before_record_is_not_adopted() -> None:
    # The transcript may show the fallback model's replies before the record.
    session = _make_session(model="sonnet")
    runtime = _make_runtime(session)
    tailer, source = _make_tailer(runtime)

    source.feed(_jsonl(_assistant_record(message_id="m1", model="claude-opus-5-6")))
    await tailer._drain()
    source.feed(_jsonl(_fallback_record()))
    await tailer._drain()

    model_updates = [
        c.kwargs["model"]
        for c in runtime.update_session_fields.call_args_list
        if "model" in c.kwargs
    ]
    # First adopted by the reply, then restored by the record.
    assert model_updates == ["opus", "sonnet"]
    resolved = [
        c.kwargs["resolved_model"]
        for c in runtime.update_session_fields.call_args_list
        if "resolved_model" in c.kwargs
    ]
    assert resolved == ["opus"]
    state = _fallback_state(runtime)
    assert state is not None and state["original"] == "sonnet"


@pytest.mark.asyncio
async def test_reply_after_record_keeps_chosen_model() -> None:
    session = _make_session(model="sonnet", resolved_model="sonnet")
    runtime = _make_runtime(session)

    async def _update(session_id: str, **fields):
        for key, value in fields.items():
            if hasattr(session, key):
                setattr(session, key, value)

    runtime.update_session_fields.side_effect = _update
    tailer, source = _make_tailer(runtime)

    source.feed(_jsonl(_fallback_record()))
    await tailer._drain()
    source.feed(_jsonl(_assistant_record(message_id="m2", model="claude-opus-5-6")))
    await tailer._drain()

    assert not any(
        "model" in c.kwargs for c in runtime.update_session_fields.call_args_list
    )
    resolved = [
        c.kwargs["resolved_model"]
        for c in runtime.update_session_fields.call_args_list
        if "resolved_model" in c.kwargs
    ]
    assert resolved == ["opus"]
    assert _model_change_events(runtime) == []


@pytest.mark.asyncio
async def test_third_model_clears_fallback_state() -> None:
    session = _make_session(model="sonnet", resolved_model="opus")
    session.transport_state["safeguard_fallback"] = {
        "original": "sonnet",
        "fallback": "opus",
        "attempts": 1,
        "next_try_at": "2026-12-24T10:00:00+00:00",
    }
    runtime = _make_runtime(session)

    async def _update(session_id: str, **fields):
        for key, value in fields.items():
            if hasattr(session, key):
                setattr(session, key, value)

    runtime.update_session_fields.side_effect = _update
    tailer, source = _make_tailer(runtime)

    source.feed(_jsonl(_assistant_record(message_id="m3", model="claude-haiku-5-5")))
    await tailer._drain()

    cleared = [
        c.kwargs["transport_state"]
        for c in runtime.update_session_fields.call_args_list
        if "transport_state" in c.kwargs
    ]
    assert cleared and "safeguard_fallback" not in cleared[-1]
    adopted = [
        c.kwargs["model"]
        for c in runtime.update_session_fields.call_args_list
        if "model" in c.kwargs
    ]
    assert adopted == ["haiku"]


@pytest.mark.asyncio
async def test_fallback_record_missing_original_uses_selected_model() -> None:
    session = _make_session(model="sonnet")
    runtime = _make_runtime(session)
    tailer, source = _make_tailer(runtime)

    source.feed(_jsonl(_fallback_record(original=None, fallback="claude-opus-5-6")))
    await tailer._drain()

    state = _fallback_state(runtime)
    assert state is not None
    assert state["original"] == "sonnet"
    assert state["fallback"] == "opus"


@pytest.mark.asyncio
async def test_compaction_resets_fallback_attempts() -> None:
    session = _make_session(model="sonnet")
    session.transport_state["safeguard_fallback"] = {
        "original": "sonnet",
        "fallback": "opus",
        "attempts": 2,
        "next_try_at": "2026-12-24T10:00:00+00:00",
    }
    runtime = _make_runtime(session)
    tailer, source = _make_tailer(runtime)

    source.feed(
        _jsonl(
            {
                "type": "system",
                "subtype": "compact_boundary",
                "compactMetadata": {"trigger": "auto"},
            }
        )
    )
    await tailer._drain()

    state = _fallback_state(runtime)
    assert state is not None
    assert state["attempts"] == 0
    assert state["next_try_at"] is None
