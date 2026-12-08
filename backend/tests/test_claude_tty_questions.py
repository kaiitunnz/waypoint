import asyncio
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from waypoint.backends.claude_tty.normalize import TranscriptNormalizer
from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin
from waypoint.questions import QuestionLiveness
from waypoint.runtime import SessionRuntime
from waypoint.schemas import (
    AWAITING_ANSWER_KEY,
    EventKind,
    PendingQuestionAsk,
    SessionInputRequest,
    SessionRecord,
    SessionSource,
    SessionStatus,
)
from waypoint.settings import Settings
from waypoint.storage import Storage


def make_runtime(tmp_path: Path) -> SessionRuntime:
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    runtime = SessionRuntime(settings, Storage(settings.database_path))
    session_dir = settings.sessions_dir / "s1"
    session_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    runtime.storage.create_session(
        SessionRecord(
            id="s1",
            backend="claude_code",
            source=SessionSource.MANAGED,
            transport="claude_tty",
            title="tty",
            cwd="/tmp",
            status=SessionStatus.WAITING_INPUT,
            created_at=now,
            updated_at=now,
            last_event_at=now,
            raw_log_path=str(session_dir / "raw.log"),
            structured_log_path=str(session_dir / "events.jsonl"),
        )
    )
    return runtime


def fake_transport(runtime: SessionRuntime, monkeypatch) -> MagicMock:
    transport = MagicMock()
    transport.send_input = AsyncMock()
    monkeypatch.setattr(runtime, "transport_for", lambda session: transport)
    return transport


async def ask(runtime: SessionRuntime, tool_use_id: str) -> None:
    await runtime._emit_adapter_event(
        "s1",
        EventKind.TOOL_CALL,
        "AskUserQuestion",
        {"tool_name": "AskUserQuestion", "tool_use_id": tool_use_id},
        SessionStatus.WAITING_INPUT,
    )


async def answer(
    plugin: ClaudeTtyPlugin, runtime: SessionRuntime, tool_use_id: str | None
) -> None:
    await plugin.answer_question(
        runtime, runtime.get_session("s1"), '"Q"="A"', tool_use_id, None
    )


async def test_open_questions_follow_the_transcript_rule(tmp_path) -> None:
    runtime = make_runtime(tmp_path)
    for tool_use_id in ("answered", "closed", "open"):
        await ask(runtime, tool_use_id)
    await runtime._record_user_event(
        "s1",
        "a",
        submit=True,
        extra_metadata={"kind": "ask_user_question_answer", "tool_use_id": "answered"},
    )
    await runtime._emit_adapter_event(
        "s1",
        EventKind.TOOL_RESULT,
        "InputValidationError",
        {"tool_use_id": "closed", "is_error": True},
        SessionStatus.RUNNING,
    )

    assert runtime.storage.open_question_tool_use_ids("s1") == ["open"]
    assert runtime.storage.open_question_tool_use_ids("other") == []


async def test_open_questions_lookup_is_index_driven(tmp_path) -> None:
    runtime = make_runtime(tmp_path)
    await ask(runtime, "q1")
    connection = runtime.storage.connection
    statements: list[str] = []
    connection.set_trace_callback(statements.append)
    try:
        runtime.storage.open_question_tool_use_ids("s1")
    finally:
        connection.set_trace_callback(None)
    (query,) = [sql for sql in statements if "AskUserQuestion" in sql]

    plan = " | ".join(
        row["detail"] for row in connection.execute(f"EXPLAIN QUERY PLAN {query}")
    )

    # A per-question scan of the session's events made answers take seconds.
    assert "USING INDEX idx_events_tool_name" in plan
    assert "USING INDEX idx_events_tool_use_id" in plan
    assert "idx_events_session_seq" not in plan
    assert "TEMP B-TREE" not in plan


async def test_older_question_stays_answerable_after_a_newer_one(
    tmp_path, monkeypatch
) -> None:
    runtime = make_runtime(tmp_path)
    transport = fake_transport(runtime, monkeypatch)
    plugin = ClaudeTtyPlugin()
    await ask(runtime, "q1")
    await ask(runtime, "q2")

    await answer(plugin, runtime, "q1")
    assert runtime.storage.open_question_tool_use_ids("s1") == ["q2"]
    await answer(plugin, runtime, "q2")

    assert runtime.storage.open_question_tool_use_ids("s1") == []
    assert transport.send_input.await_count == 2


async def test_answer_survives_a_fresh_plugin(tmp_path, monkeypatch) -> None:
    runtime = make_runtime(tmp_path)
    fake_transport(runtime, monkeypatch)
    await ask(runtime, "q1")

    await answer(ClaudeTtyPlugin(), runtime, "q1")

    events = runtime.storage.list_events("s1")
    assert events[-1].kind is EventKind.TOOL_RESULT
    assert events[-1].metadata["tool_use_id"] == "q1"
    assert events[-2].metadata["kind"] == "ask_user_question_answer"


async def test_answer_without_id_targets_latest_open(tmp_path, monkeypatch) -> None:
    runtime = make_runtime(tmp_path)
    fake_transport(runtime, monkeypatch)
    plugin = ClaudeTtyPlugin()
    await ask(runtime, "q1")
    await ask(runtime, "q2")

    await answer(plugin, runtime, None)

    assert runtime.storage.open_question_tool_use_ids("s1") == ["q1"]


@pytest.mark.parametrize("tool_use_id", [None, "unknown"])
async def test_answer_rejects_without_an_open_question(
    tmp_path, monkeypatch, tool_use_id
) -> None:
    runtime = make_runtime(tmp_path)
    transport = fake_transport(runtime, monkeypatch)

    with pytest.raises(HTTPException) as exc:
        await answer(ClaudeTtyPlugin(), runtime, tool_use_id)

    assert exc.value.status_code == 400
    transport.send_input.assert_not_called()


async def test_failed_send_keeps_the_question_open(tmp_path, monkeypatch) -> None:
    runtime = make_runtime(tmp_path)
    transport = fake_transport(runtime, monkeypatch)
    transport.send_input.side_effect = HTTPException(status_code=400, detail="x")
    plugin = ClaudeTtyPlugin()
    await ask(runtime, "q1")

    with pytest.raises(HTTPException):
        await answer(plugin, runtime, "q1")

    assert runtime.storage.open_question_tool_use_ids("s1") == ["q1"]
    transport.send_input.side_effect = None
    await answer(plugin, runtime, "q1")
    assert runtime.storage.open_question_tool_use_ids("s1") == []


async def test_concurrent_answers_send_once(tmp_path, monkeypatch) -> None:
    runtime = make_runtime(tmp_path)
    transport = fake_transport(runtime, monkeypatch)
    gate = asyncio.Event()

    async def slow_send(*args, **kwargs) -> None:
        await gate.wait()

    transport.send_input.side_effect = slow_send
    plugin = ClaudeTtyPlugin()
    await ask(runtime, "q1")

    first = asyncio.create_task(answer(plugin, runtime, "q1"))
    await asyncio.sleep(0)
    with pytest.raises(HTTPException) as exc:
        await answer(plugin, runtime, "q1")
    gate.set()
    await first

    assert exc.value.status_code == 409
    assert transport.send_input.await_count == 1


async def cancel(runtime: SessionRuntime, tool_use_id: str) -> SessionRecord:
    return await runtime.cancel_question("s1", tool_use_id)


async def test_cancel_closes_only_the_proxy_without_touching_the_pane(
    tmp_path, monkeypatch
) -> None:
    runtime = make_runtime(tmp_path)
    transport = fake_transport(runtime, monkeypatch)
    transport.has_pending_approval = MagicMock(return_value=False)
    await ask(runtime, "q1")
    await ask(runtime, "q2")

    updated = await cancel(runtime, "q1")

    assert runtime.storage.open_question_tool_use_ids("s1") == ["q2"]
    transport.send_input.assert_not_called()
    note = runtime.storage.list_events("s1")[-1]
    assert note.kind is EventKind.SYSTEM_NOTE
    assert note.metadata["kind"] == "ask_user_question_cancelled"
    assert note.metadata["tool_use_id"] == "q1"
    # Another question is still waiting on the human.
    assert updated.status is SessionStatus.WAITING_INPUT


async def test_cancelling_the_last_question_marks_the_idle_tui_idle(
    tmp_path, monkeypatch
) -> None:
    runtime = make_runtime(tmp_path)
    transport = fake_transport(runtime, monkeypatch)
    transport.has_pending_approval = MagicMock(return_value=False)
    await ask(runtime, "q1")

    updated = await cancel(runtime, "q1")

    assert updated.status is SessionStatus.IDLE


async def test_cancel_keeps_waiting_while_an_approval_is_pending(
    tmp_path, monkeypatch
) -> None:
    runtime = make_runtime(tmp_path)
    transport = fake_transport(runtime, monkeypatch)
    transport.has_pending_approval = MagicMock(return_value=True)
    await ask(runtime, "q1")

    updated = await cancel(runtime, "q1")

    assert updated.status is SessionStatus.WAITING_INPUT


async def test_cancel_rejects_a_resolved_question(tmp_path, monkeypatch) -> None:
    runtime = make_runtime(tmp_path)
    fake_transport(runtime, monkeypatch)
    plugin = ClaudeTtyPlugin()
    await ask(runtime, "q1")
    await answer(plugin, runtime, "q1")

    with pytest.raises(HTTPException) as exc:
        await cancel(runtime, "q1")

    assert exc.value.status_code == 400
    assert not any(
        event.metadata.get("kind") == "ask_user_question_cancelled"
        for event in runtime.storage.list_events("s1")
    )


async def test_cancel_is_unavailable_while_the_pane_is_detached(
    tmp_path, monkeypatch
) -> None:
    runtime = make_runtime(tmp_path)
    fake_transport(runtime, monkeypatch)
    await ask(runtime, "q1")
    runtime.storage.update_session("s1", status=SessionStatus.EXITED)

    with pytest.raises(HTTPException) as exc:
        await cancel(runtime, "q1")

    assert exc.value.status_code == 409
    assert runtime.storage.open_question_tool_use_ids("s1") == ["q1"]


async def test_cancel_conflicts_with_an_answer_in_flight(tmp_path, monkeypatch) -> None:
    runtime = make_runtime(tmp_path)
    transport = fake_transport(runtime, monkeypatch)
    gate = asyncio.Event()

    async def slow_send(*args, **kwargs) -> None:
        await gate.wait()

    transport.send_input.side_effect = slow_send
    plugin = ClaudeTtyPlugin()
    await ask(runtime, "q1")

    first = asyncio.create_task(answer(plugin, runtime, "q1"))
    await asyncio.sleep(0)
    with pytest.raises(HTTPException) as exc:
        await cancel(runtime, "q1")
    gate.set()
    await first

    assert exc.value.status_code == 409
    assert runtime.storage.open_question_tool_use_ids("s1") == []


# ── Turn ends while a question is open ──────────────────────────────────────


def input_transport(runtime: SessionRuntime, monkeypatch) -> MagicMock:
    transport = fake_transport(runtime, monkeypatch)
    transport.is_structured = False
    transport.input_blocked = AsyncMock(return_value=False)
    transport.has_pending_approval = MagicMock(return_value=False)
    return transport


async def task_notification_turn(runtime: SessionRuntime) -> None:
    """A Monitor event starts a fresh turn that ends without a reply."""
    await runtime._emit_adapter_event(
        "s1",
        EventKind.SYSTEM_NOTE,
        'Monitor event: "build finished"',
        {"method": "task_notification"},
        SessionStatus.RUNNING,
    )
    await end_turn(runtime)


async def end_turn(runtime: SessionRuntime) -> None:
    await runtime._emit_adapter_event(
        "s1",
        EventKind.SYSTEM_NOTE,
        "Turn complete",
        {"method": "result", "stop_reason": "end_turn"},
        SessionStatus.IDLE,
    )


def last_event(runtime: SessionRuntime):
    return runtime.storage.list_events("s1")[-1]


async def test_a_clarification_exchange_keeps_the_wait(tmp_path, monkeypatch) -> None:
    runtime = make_runtime(tmp_path)
    input_transport(runtime, monkeypatch)
    await ask(runtime, "q1")

    for text in ("What does option A change?", "And option B?"):
        await runtime.handle_input("s1", SessionInputRequest(text=text))
        assert runtime.get_session("s1").status is SessionStatus.RUNNING
        await runtime._emit_adapter_event(
            "s1",
            EventKind.AGENT_OUTPUT,
            "It changes the default.",
            {"method": "assistant.text"},
            SessionStatus.RUNNING,
        )
        await end_turn(runtime)

        session = runtime.get_session("s1")
        assert session.status is SessionStatus.WAITING_INPUT
        assert session.awaiting_answer
    assert runtime.storage.open_question_tool_use_ids("s1") == ["q1"]


async def test_answered_question_lets_the_turn_end_idle(tmp_path, monkeypatch) -> None:
    runtime = make_runtime(tmp_path)
    fake_transport(runtime, monkeypatch)
    await ask(runtime, "q1")
    await answer(ClaudeTtyPlugin(), runtime, "q1")

    await end_turn(runtime)

    assert runtime.get_session("s1").status is SessionStatus.IDLE


async def test_closed_question_lets_the_turn_end_idle(tmp_path, monkeypatch) -> None:
    runtime = make_runtime(tmp_path)
    fake_transport(runtime, monkeypatch)
    await ask(runtime, "q1")
    monkeypatch.setattr(
        runtime.questions,
        "liveness",
        lambda session, ids: dict.fromkeys(ids, QuestionLiveness.CLOSED),
    )

    await task_notification_turn(runtime)

    assert runtime.get_session("s1").status is SessionStatus.IDLE


async def test_cancel_after_a_settled_wait_marks_idle(tmp_path, monkeypatch) -> None:
    runtime = make_runtime(tmp_path)
    input_transport(runtime, monkeypatch)
    await ask(runtime, "q1")
    await task_notification_turn(runtime)

    updated = await cancel(runtime, "q1")

    assert updated.status is SessionStatus.IDLE


async def test_cancel_keeps_waiting_on_an_older_open_question(
    tmp_path, monkeypatch
) -> None:
    runtime = make_runtime(tmp_path)
    input_transport(runtime, monkeypatch)
    await ask(runtime, "q_old")
    await runtime.handle_input("s1", SessionInputRequest(text="do this instead"))
    await end_turn(runtime)
    await ask(runtime, "q_new")

    updated = await cancel(runtime, "q_new")

    assert updated.status is SessionStatus.WAITING_INPUT
    assert (await cancel(runtime, "q_old")).status is SessionStatus.IDLE


async def test_relaunch_note_keeps_the_wait(tmp_path, monkeypatch) -> None:
    runtime = make_runtime(tmp_path)
    fake_transport(runtime, monkeypatch)
    await ask(runtime, "q1")

    await runtime._record_system_event(
        "s1", "Restarted Claude TUI session", status=SessionStatus.IDLE
    )

    assert runtime.get_session("s1").status is SessionStatus.WAITING_INPUT


# ── awaiting_answer ──────────────────────────────────────────────────────────


async def test_a_turn_ending_on_the_question_is_awaiting_an_answer(
    tmp_path, monkeypatch
) -> None:
    runtime = make_runtime(tmp_path)
    input_transport(runtime, monkeypatch)
    await ask(runtime, "q1")
    assert not runtime.get_session("s1").awaiting_answer

    await task_notification_turn(runtime)

    session = runtime.get_session("s1")
    assert session.status is SessionStatus.WAITING_INPUT
    assert session.awaiting_answer
    metadata = last_event(runtime).metadata
    assert metadata["status"] == SessionStatus.WAITING_INPUT
    assert metadata[AWAITING_ANSWER_KEY] is True


async def test_the_dismissal_status_update_settles_awaiting(
    tmp_path, monkeypatch
) -> None:
    runtime = make_runtime(tmp_path)
    input_transport(runtime, monkeypatch)
    await ask(runtime, "q1")

    await runtime.update_session_fields("s1", status=SessionStatus.IDLE)

    session = runtime.get_session("s1")
    assert session.status is SessionStatus.WAITING_INPUT
    assert session.awaiting_answer


async def test_a_pending_approval_keeps_the_wait_but_not_awaiting(
    tmp_path, monkeypatch
) -> None:
    runtime = make_runtime(tmp_path)
    transport = input_transport(runtime, monkeypatch)
    transport.has_pending_approval = MagicMock(return_value=True)
    await ask(runtime, "q1")

    await end_turn(runtime)

    session = runtime.get_session("s1")
    assert session.status is SessionStatus.WAITING_INPUT
    assert not session.awaiting_answer


async def test_awaiting_survives_a_status_reassert_and_clears_on_change(
    tmp_path, monkeypatch
) -> None:
    runtime = make_runtime(tmp_path)
    input_transport(runtime, monkeypatch)
    await ask(runtime, "q1")
    await end_turn(runtime)

    await runtime._record_system_event(
        "s1", "Model changed", status=SessionStatus.WAITING_INPUT
    )
    assert runtime.get_session("s1").awaiting_answer
    runtime.storage.update_session("s1", status=SessionStatus.WAITING_INPUT)
    assert runtime.get_session("s1").awaiting_answer

    await runtime.handle_input("s1", SessionInputRequest(text="[wp-msg] hi"))
    session = runtime.get_session("s1")
    assert session.status is SessionStatus.RUNNING
    assert not session.awaiting_answer


async def test_an_approval_request_clears_awaiting(tmp_path, monkeypatch) -> None:
    runtime = make_runtime(tmp_path)
    input_transport(runtime, monkeypatch)
    await ask(runtime, "q1")
    await end_turn(runtime)

    await runtime._emit_adapter_event(
        "s1",
        EventKind.APPROVAL_REQUEST,
        "Bash",
        {"approval_id": "a1"},
        SessionStatus.WAITING_INPUT,
    )

    assert not runtime.get_session("s1").awaiting_answer


async def test_a_failed_send_restores_awaiting(tmp_path, monkeypatch) -> None:
    runtime = make_runtime(tmp_path)
    transport = input_transport(runtime, monkeypatch)
    await ask(runtime, "q1")
    await end_turn(runtime)
    transport.send_input.side_effect = RuntimeError("pane gone")

    with pytest.raises(RuntimeError):
        await runtime.handle_input("s1", SessionInputRequest(text="[wp-msg] hi"))

    session = runtime.get_session("s1")
    assert session.status is SessionStatus.WAITING_INPUT
    assert session.awaiting_answer


async def test_answering_clears_awaiting(tmp_path, monkeypatch) -> None:
    runtime = make_runtime(tmp_path)
    input_transport(runtime, monkeypatch)
    await ask(runtime, "q1")
    await end_turn(runtime)

    await answer(ClaudeTtyPlugin(), runtime, "q1")

    assert not runtime.get_session("s1").awaiting_answer


async def test_closing_open_questions_ends_a_settled_wait(
    tmp_path, monkeypatch
) -> None:
    runtime = make_runtime(tmp_path)
    input_transport(runtime, monkeypatch)
    await ask(runtime, "q1")
    await end_turn(runtime)
    assert runtime.get_session("s1").awaiting_answer

    await runtime.questions.close_open("s1", "Question closed: new conversation")

    assert runtime.storage.open_question_tool_use_ids("s1") == []
    session = runtime.get_session("s1")
    assert session.status is SessionStatus.IDLE
    assert not session.awaiting_answer


# The record Claude Code 2.1.339 writes once a popup holding a multiple-choice
# question is dismissed: the tool_use carries `multiSelect` for each question.
MIXED_FORM = [
    {
        "question": "Which fruits do you like?",
        "header": "Fruits",
        "multiSelect": True,
        "options": [
            {"label": "Apple", "description": "Apple"},
            {"label": "Banana", "description": "Banana"},
            {"label": "Cherry", "description": "Cherry"},
        ],
    },
    {
        "question": "Which color?",
        "header": "Color",
        "multiSelect": False,
        "options": [
            {"label": "Red", "description": "Red"},
            {"label": "Blue", "description": "Blue"},
        ],
    },
]


async def surface_form(runtime: SessionRuntime, tool_use_id: str) -> None:
    record = {
        "type": "assistant",
        "message": {
            "id": "m1",
            "stop_reason": "tool_use",
            "content": [
                {
                    "type": "tool_use",
                    "id": tool_use_id,
                    "name": "AskUserQuestion",
                    "input": {"questions": MIXED_FORM},
                }
            ],
        },
    }
    for event in TranscriptNormalizer().process_record(record):
        await runtime._emit_adapter_event(
            "s1", event.kind, event.text, event.metadata, event.status
        )


async def test_multiple_choice_form_reaches_the_pending_feed(tmp_path) -> None:
    runtime = make_runtime(tmp_path)

    await surface_form(runtime, "q1")

    [item] = (await runtime.asks.snapshot()).items
    assert isinstance(item, PendingQuestionAsk)
    assert item.availability == "actionable"
    assert item.question.tool_use_id == "q1"
    assert [
        (prompt.question, prompt.multi_select, [o.label for o in prompt.options])
        for prompt in item.question.questions
    ] == [
        ("Which fruits do you like?", True, ["Apple", "Banana", "Cherry"]),
        ("Which color?", False, ["Red", "Blue"]),
    ]
    assert runtime.get_session("s1").status is SessionStatus.WAITING_INPUT


async def test_several_choices_reach_claude_as_one_answer(
    tmp_path, monkeypatch
) -> None:
    runtime = make_runtime(tmp_path)
    transport = fake_transport(runtime, monkeypatch)
    await surface_form(runtime, "q1")
    text = '"Which fruits do you like?"="Apple, Cherry", "Which color?"="Blue"'
    answers = [
        {"question": "Which fruits do you like?", "answer": "Apple, Cherry"},
        {"question": "Which color?", "answer": "Blue"},
    ]

    await ClaudeTtyPlugin().answer_question(
        runtime, runtime.get_session("s1"), text, "q1", answers
    )

    sent = transport.send_input.await_args.args[1]
    assert f"User has answered your questions: {text}." in sent
    answered = next(
        event
        for event in runtime.storage.list_events("s1")
        if event.metadata.get("kind") == "ask_user_question_answer"
    )
    assert answered.metadata["answers"] == answers
    assert runtime.storage.open_question_tool_use_ids("s1") == []
