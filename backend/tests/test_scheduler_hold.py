"""Holding automatic delivery: the scheduler fires nothing and the held queue
releases nothing on its own, until a resume."""

import asyncio
import json
import shutil
import sqlite3
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from restore_harness import (
    RELEASE_SETTLE_SECONDS,
    add_session,
    held_texts,
    make_runtime,
    started,
    stub_restores,
    until,
)
from test_held import (
    BlockingTransport,
    agent_send,
    blocking_runtime,
    record_blocked_dispatches,
    record_dispatches,
    settle,
)
from waypoint.api import create_app
from waypoint.cli import app as cli_app
from waypoint.client import WaypointClient
from waypoint.runtime import WAKE_INPUT_TEXT, PreparedInput, SessionRuntime
from waypoint.schemas import (
    HeldMessageOrigin,
    HeldMessageRecord,
    HeldReason,
    IdleMessageBatchMode,
    ScheduleCreateRequest,
    ScheduledMessageCreateRequest,
    ScheduledMessageRecord,
    ScheduledMessageStatus,
    ScheduledMessageTrigger,
    ScheduledSessionRecord,
    SchedulerHoldReason,
    SchedulerState,
    ScheduleStatus,
    SessionEnvelope,
    SessionInputRequest,
    SessionRecord,
    SessionStatus,
)
from waypoint.settings import Settings
from waypoint.storage import Storage

pytestmark = pytest.mark.usefixtures("isolate_waypoint_env")

HELD_PAUSES = ["schedules", "held_messages"]


def runtime_with_session(tmp_path: Path) -> SessionRuntime:
    runtime = make_runtime(tmp_path)
    add_session(runtime, "s1")
    return runtime


def timing(cron: str | None) -> dict[str, Any]:
    if cron is None:
        return {"delay_seconds": 0}
    return {"cron": cron, "timezone": "UTC"}


def overdue_message(
    runtime: SessionRuntime,
    text: str,
    *,
    session_id: str = "s1",
    overdue: timedelta = timedelta(seconds=1),
    cron: str | None = None,
) -> ScheduledMessageRecord:
    record = runtime.scheduler.create_message_schedule(
        session_id, ScheduledMessageCreateRequest(text=text, **timing(cron))
    )
    return runtime.storage.update_scheduled_message(
        record.id, scheduled_at=datetime.now(UTC) - overdue
    )


def idle_message(
    runtime: SessionRuntime,
    text: str,
    *,
    session_id: str = "s1",
    mode: IdleMessageBatchMode = IdleMessageBatchMode.WITH_PREVIOUS,
) -> ScheduledMessageRecord:
    return runtime.scheduler.create_message_schedule(
        session_id,
        ScheduledMessageCreateRequest(
            text=text,
            trigger=ScheduledMessageTrigger.IDLE,
            idle_batch_mode=mode,
        ),
    )


def overdue_launch(
    runtime: SessionRuntime,
    title: str,
    *,
    overdue: timedelta = timedelta(seconds=1),
    cron: str | None = None,
) -> ScheduledSessionRecord:
    schedule = runtime.scheduler.create_schedule(
        ScheduleCreateRequest(backend="codex", cwd="/tmp", title=title, **timing(cron))
    )
    return runtime.storage.update_schedule(
        schedule.id, scheduled_at=datetime.now(UTC) - overdue
    )


def record_launches(
    runtime: SessionRuntime,
    monkeypatch: pytest.MonkeyPatch,
    during: Callable[[], object] | None = None,
) -> list[str]:
    launched: list[str] = []

    async def fake_create_session(request: Any, **_kwargs: Any) -> SessionRecord:
        launched.append(request.title)
        if during is not None:
            during()
        return runtime.get_session("s1")

    monkeypatch.setattr(runtime, "create_session", fake_create_session)
    return launched


def stored_message(runtime: SessionRuntime, message_id: str) -> ScheduledMessageRecord:
    record = runtime.storage.get_scheduled_message(message_id)
    assert record is not None
    return record


def stored_launch(runtime: SessionRuntime, schedule_id: str) -> ScheduledSessionRecord:
    schedule = runtime.storage.get_schedule(schedule_id)
    assert schedule is not None
    return schedule


def set_status(runtime: SessionRuntime, session_id: str, status: SessionStatus) -> None:
    runtime.storage.update_session(session_id, status=status)


def request_hold(runtime: SessionRuntime, text: str) -> Path:
    path = runtime.settings.scheduler_hold_request_path
    path.write_text(text, encoding="utf-8")
    return path


# ── The start request ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "note"),
    [("  restored from the 14:00 copy\n", "restored from the 14:00 copy"), ("", None)],
)
async def test_a_requested_start_is_held_and_consumes_the_request(
    tmp_path: Path, text: str, note: str | None
) -> None:
    runtime = make_runtime(tmp_path)
    path = request_hold(runtime, text)
    assert not runtime.scheduler.is_held()  # construction alone reads nothing

    async with started(runtime):
        state = runtime.scheduler.state()

    assert state.held and state.since is not None
    assert state.reason is SchedulerHoldReason.STARTUP
    assert state.note == note
    assert state.paused == HELD_PAUSES
    assert not path.exists()


async def test_a_start_without_a_request_runs(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)

    async with started(runtime):
        assert runtime.scheduler.state() == SchedulerState()


def test_an_unreadable_request_still_holds(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    runtime.settings.scheduler_hold_request_path.mkdir()

    runtime.scheduler.consume_hold_request()

    state = runtime.scheduler.state()
    assert (state.reason, state.note) == (SchedulerHoldReason.STARTUP, None)


def test_a_request_with_undecodable_bytes_holds(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    runtime.settings.scheduler_hold_request_path.write_bytes(b"copy \xff")

    runtime.scheduler.consume_hold_request()

    assert runtime.scheduler.state().note == "copy �"


def test_a_hold_that_cannot_be_stored_keeps_the_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    path = request_hold(runtime, "restored")

    def fail(*_args: Any) -> None:
        raise sqlite3.OperationalError("disk is full")

    monkeypatch.setattr(runtime.storage, "hold_scheduler", fail)
    with pytest.raises(sqlite3.OperationalError):
        runtime.scheduler.consume_hold_request()

    assert path.exists()


def test_a_requested_hold_is_in_the_database_file(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    request_hold(runtime, "restored")

    runtime.scheduler.consume_hold_request()
    # Without its write-ahead log, as a power failure may leave it.
    copy = tmp_path / "database-only.db"
    shutil.copy(runtime.settings.database_path, copy)

    with sqlite3.connect(copy) as connection:
        notes = connection.execute("SELECT note FROM scheduler_hold").fetchall()
    assert notes == [("restored",)]


async def test_a_request_is_stored_before_the_rest_of_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    request_hold(runtime, "")

    def fail() -> None:
        raise RuntimeError("start failed")

    monkeypatch.setattr(runtime.held, "start", fail)
    with pytest.raises(RuntimeError):
        await runtime.start()

    assert runtime.scheduler.is_held()
    await runtime.stop()


async def test_the_hold_survives_restarts_until_resumed(tmp_path: Path) -> None:
    first = make_runtime(tmp_path)
    request_hold(first, "restored")
    async with started(first):
        held = first.scheduler.state()

    second = make_runtime(tmp_path)
    async with started(second):
        assert second.scheduler.state() == held
        second.scheduler.resume()

    third = make_runtime(tmp_path)
    async with started(third):
        assert not third.scheduler.is_held()


async def test_a_command_hold_survives_a_start(tmp_path: Path) -> None:
    first = make_runtime(tmp_path)
    held = first.scheduler.hold()
    assert (held.reason, held.note) == (SchedulerHoldReason.COMMAND, None)

    second = make_runtime(tmp_path)
    async with started(second):
        assert second.scheduler.state() == held

    third = make_runtime(tmp_path)
    path = request_hold(third, "restored")
    async with started(third):
        # The hold already there keeps its since and reason and takes the note.
        assert third.scheduler.state() == held.model_copy(update={"note": "restored"})
    assert not path.exists()


async def test_holding_again_changes_nothing(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    request_hold(runtime, "restored")
    runtime.scheduler.consume_hold_request()
    held = runtime.scheduler.state()

    assert runtime.scheduler.hold() == held
    assert runtime.scheduler.resume() == SchedulerState()
    assert runtime.scheduler.resume() == SchedulerState()


async def test_a_requested_start_delivers_nothing_until_resumed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A restored database: everything in it is overdue or queued."""
    before = runtime_with_session(tmp_path)
    once = overdue_message(before, "once")
    idle = idle_message(before, "when idle")
    launch = overdue_launch(before, "one-time")
    old = timedelta(minutes=5)
    recurring = overdue_message(before, "tick", cron="0 9 * * *", overdue=old)
    recurring_launch = overdue_launch(before, "tock", cron="0 9 * * *", overdue=old)
    before.storage.create_held_message(
        HeldMessageRecord(
            id="queued",
            session_id="s1",
            origin=HeldMessageOrigin.AGENT,
            text="queued",
            created_at=datetime.now(UTC),
            hold_reason=HeldReason.DIALOG,
        )
    )
    before.storage.close()

    runtime = make_runtime(tmp_path)
    request_hold(runtime, "restored")
    stub_restores(monkeypatch, {})
    sent = record_dispatches(runtime, monkeypatch)
    launched = record_launches(runtime, monkeypatch)

    async with started(runtime):
        await asyncio.sleep(RELEASE_SETTLE_SECONDS)

        assert (sent, launched) == ([], [])
        assert held_texts(runtime.storage, "s1") == ["queued"]
        for message in (once, idle, recurring):
            assert stored_message(runtime, message.id) == message
        for schedule in (launch, recurring_launch):
            assert stored_launch(runtime, schedule.id) == schedule

        runtime.scheduler.resume()
        await until(lambda: len(sent) == 3 and launched == ["one-time"])
        await asyncio.sleep(RELEASE_SETTLE_SECONDS)

        assert sorted(sent) == ["once", "queued", "when idle"]
        assert launched == ["one-time"]
        assert held_texts(runtime.storage, "s1") == []
        # Occurrences past the grace window are advanced and not run.
        for record in (
            stored_message(runtime, recurring.id),
            stored_launch(runtime, recurring_launch.id),
        ):
            assert record.scheduled_at > datetime.now(UTC)
            assert record.last_run_at is None


# ── Nothing fires while held ─────────────────────────────────────────────────


async def test_a_held_pass_fires_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = runtime_with_session(tmp_path)
    sent = record_dispatches(runtime, monkeypatch)
    launched = record_launches(runtime, monkeypatch)
    once = overdue_message(runtime, "once")
    idle = idle_message(runtime, "when idle")
    launch = overdue_launch(runtime, "one-time")
    recurring = overdue_message(runtime, "tick", cron="* * * * *")
    recurring_launch = overdue_launch(runtime, "tock", cron="* * * * *")
    runtime.scheduler.hold()

    await runtime.scheduler._fire_due_schedules()

    assert (sent, launched) == ([], [])
    for message in (once, idle, recurring):
        assert stored_message(runtime, message.id) == message
    for schedule in (launch, recurring_launch):
        assert stored_launch(runtime, schedule.id) == schedule
    assert runtime.scheduler._compute_wait_seconds() > 1


async def test_a_held_pass_resolves_no_idle_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # With nothing time-due, a pass goes straight to the idle messages, where
    # one whose session is gone would be resolved as failed.
    runtime = runtime_with_session(tmp_path)
    sent = record_dispatches(runtime, monkeypatch)
    add_session(runtime, "gone")
    orphan = idle_message(runtime, "orphan", session_id="gone")
    runtime.storage.connection.execute("DELETE FROM sessions WHERE id = 'gone'")
    idle = idle_message(runtime, "when idle")
    runtime.scheduler.hold()

    await runtime.scheduler._fire_due_schedules()

    assert sent == []
    for message in (orphan, idle):
        assert stored_message(runtime, message.id) == message


async def test_a_hold_made_mid_pass_stops_the_remaining_launches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = runtime_with_session(tmp_path)
    record_dispatches(runtime, monkeypatch)
    launched = record_launches(runtime, monkeypatch, during=runtime.scheduler.hold)
    first = overdue_launch(runtime, "first", overdue=timedelta(seconds=3))
    second = overdue_launch(runtime, "second", overdue=timedelta(seconds=2))
    recurring = overdue_launch(runtime, "third", cron="* * * * *")

    await runtime.scheduler._fire_due_schedules()

    assert launched == ["first"]
    assert stored_launch(runtime, first.id).status == ScheduleStatus.LAUNCHED
    assert stored_launch(runtime, second.id) == second
    assert stored_launch(runtime, recurring.id) == recurring


async def test_a_hold_made_mid_pass_stops_the_remaining_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = runtime_with_session(tmp_path)
    sent = record_dispatches(runtime, monkeypatch, during=runtime.scheduler.hold)
    overdue_message(runtime, "first", overdue=timedelta(seconds=3))
    second = overdue_message(runtime, "second", overdue=timedelta(seconds=2))
    recurring = overdue_message(runtime, "third", cron="* * * * *")
    idle = idle_message(runtime, "when idle")

    await runtime.scheduler._fire_due_schedules()

    assert sent == ["first"]
    for message in (second, recurring, idle):
        assert stored_message(runtime, message.id) == message


async def test_a_hold_stops_other_sessions_idle_batches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = runtime_with_session(tmp_path)
    add_session(runtime, "s2")
    sent = record_dispatches(runtime, monkeypatch, during=runtime.scheduler.hold)
    idle_message(runtime, "one")
    idle_message(runtime, "two", session_id="s2")

    await runtime.scheduler._fire_due_schedules()

    assert len(sent) == 1


async def test_a_firing_waiting_behind_another_send_is_queued_by_a_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = runtime_with_session(tmp_path)
    finish = asyncio.Event()
    sent: list[str] = []

    async def slow_dispatch(prepared: PreparedInput) -> SessionRecord:
        if prepared.request.text == "agent":
            await finish.wait()
        sent.append(prepared.request.text)
        return prepared.session

    monkeypatch.setattr(runtime, "dispatch_input", slow_dispatch)
    firing = overdue_message(runtime, "scheduled")
    ahead = asyncio.create_task(
        runtime.held.deliver("s1", agent_send("agent"), HeldMessageOrigin.AGENT)
    )
    await asyncio.sleep(0)
    tick = asyncio.create_task(runtime.scheduler._fire_due_schedules())
    # Claimed, so it now waits for the session's send lock.
    await until(lambda: firing.id in runtime.scheduler._sending)

    runtime.scheduler.hold()
    finish.set()
    await ahead
    await tick

    assert sent == ["agent"]
    assert held_texts(runtime.storage, "s1") == ["scheduled"]
    assert stored_message(runtime, firing.id).status == ScheduledMessageStatus.SENT
    runtime.scheduler.resume()
    await until(lambda: sent == ["agent", "scheduled"])


async def test_a_batch_cut_short_by_a_hold_goes_out_after_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = runtime_with_session(tmp_path)
    hold_after_first: list[str] = ["one"]

    def hold_once() -> None:
        if hold_after_first:
            hold_after_first.pop()
            runtime.scheduler.hold()

    sent = record_dispatches(runtime, monkeypatch, during=hold_once)
    idle_message(runtime, "one")
    idle_message(runtime, "two")
    later = idle_message(runtime, "next", mode=IdleMessageBatchMode.NEXT_CYCLE)

    await runtime.scheduler._fire_due_schedules()
    assert sent == ["one"]
    runtime.scheduler.resume()
    # The session never left idle: the delivered message started no turn.
    await runtime.scheduler._fire_due_schedules()

    assert sent == ["one", "two"]
    assert stored_message(runtime, later.id).wait_for_idle_transition


async def test_an_idle_transition_during_a_hold_releases_the_next_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = runtime_with_session(tmp_path)
    sent = record_dispatches(runtime, monkeypatch)
    idle_message(runtime, "next", mode=IdleMessageBatchMode.NEXT_CYCLE)
    runtime.scheduler.hold()

    runtime.scheduler.notify_idle("s1", datetime.now(UTC))
    await runtime.scheduler._fire_due_schedules()
    assert sent == []
    runtime.scheduler.resume()
    await runtime.scheduler._fire_due_schedules()

    assert sent == ["next"]


async def test_resume_wakes_the_running_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = runtime_with_session(tmp_path)
    sent = record_dispatches(runtime, monkeypatch)
    runtime.scheduler.hold()
    overdue_message(runtime, "once")
    await runtime.scheduler.start()
    try:
        await asyncio.sleep(0.1)
        assert sent == []
        runtime.scheduler.resume()
        await until(lambda: sent == ["once"], timeout=2)
    finally:
        await runtime.scheduler.stop()


async def test_schedules_can_be_created_and_cancelled_while_held(
    tmp_path: Path,
) -> None:
    runtime = runtime_with_session(tmp_path)
    runtime.scheduler.hold()
    message = overdue_message(runtime, "once")
    idle = idle_message(runtime, "when idle")
    launch = overdue_launch(runtime, "one-time")

    runtime.scheduler.cancel_message_schedule(message.id)
    runtime.scheduler.cancel_message_schedule(idle.id)
    runtime.scheduler.cancel_schedule(launch.id)

    assert stored_message(runtime, message.id).status == (
        ScheduledMessageStatus.CANCELLED
    )
    assert stored_message(runtime, idle.id).status == ScheduledMessageStatus.CANCELLED
    assert stored_launch(runtime, launch.id).status == ScheduleStatus.CANCELLED


async def test_send_now_delivers_while_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = runtime_with_session(tmp_path)
    sent = record_dispatches(runtime, monkeypatch)
    once = overdue_message(runtime, "once")
    recurring = overdue_message(runtime, "tick", cron="* * * * *")
    runtime.scheduler.hold()

    await runtime.scheduler.send_message_now(once.id)
    await runtime.scheduler.send_message_now(recurring.id)

    assert sent == ["once", "tick"]
    # An explicit send of a due occurrence consumes it.
    assert stored_message(runtime, recurring.id).scheduled_at > datetime.now(UTC)
    assert runtime.scheduler.is_held()


async def test_hold_and_resume_publish_the_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    published: list[tuple[str, bool]] = []

    async def publish(envelope: SessionEnvelope, **_kwargs: Any) -> None:
        published.append((envelope.type, envelope.payload["scheduler"]["held"]))

    monkeypatch.setattr(runtime.broadcast, "publish", publish)

    runtime.scheduler.hold()
    await asyncio.sleep(0)
    runtime.scheduler.resume()
    await asyncio.sleep(0)

    assert published == [
        ("schedule_list_update", True),
        ("schedule_list_update", False),
    ]


# ── The held queue ───────────────────────────────────────────────────────────


async def queue_behind_dialog(
    runtime: SessionRuntime, transport: BlockingTransport, text: str = "one"
) -> None:
    transport.pending = True
    await runtime.held.deliver("s1", agent_send(text), HeldMessageOrigin.AGENT)
    await settle(runtime)
    transport.pending = False


async def assert_stays_until_resume(
    runtime: SessionRuntime,
    sent: list[str],
    reason: HeldReason,
    unblock: Callable[[], Awaitable[None]],
) -> None:
    held = runtime.storage.list_held_messages("s1")
    assert [item.hold_reason for item in held] == [reason]
    runtime.scheduler.hold()
    await unblock()
    runtime.held.drain({"s1"})
    await asyncio.sleep(RELEASE_SETTLE_SECONDS)
    assert sent == []
    assert runtime.storage.list_held_messages("s1") == held

    runtime.scheduler.resume()
    await until(lambda: sent == [held[0].text])

    assert runtime.storage.list_held_messages("s1") == []


async def test_a_dialog_held_message_waits_out_a_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = blocking_runtime(tmp_path, monkeypatch)
    sent = record_blocked_dispatches(runtime, transport, monkeypatch)
    await queue_behind_dialog(runtime, transport)
    transport.pending = True

    async def close_dialog() -> None:
        transport.pending = False

    await assert_stays_until_resume(runtime, sent, HeldReason.DIALOG, close_dialog)


async def test_an_idle_held_message_waits_out_a_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = blocking_runtime(tmp_path, monkeypatch)
    sent = record_blocked_dispatches(runtime, transport, monkeypatch)
    set_status(runtime, "s1", SessionStatus.RUNNING)
    await runtime._deliver_wake("s1")
    await settle(runtime)

    async def finish_turn() -> None:
        set_status(runtime, "s1", SessionStatus.IDLE)

    await assert_stays_until_resume(runtime, sent, HeldReason.IDLE, finish_turn)
    assert sent == [WAKE_INPUT_TEXT]


async def test_a_restore_held_message_waits_out_a_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = runtime_with_session(tmp_path)
    restored = asyncio.Event()

    async def gated_restore(current: SessionRuntime, session: SessionRecord) -> None:
        await restored.wait()
        current.storage.update_session(session.id, status=SessionStatus.IDLE)

    stub_restores(monkeypatch, {"s1": gated_restore})
    sent = record_dispatches(runtime, monkeypatch)

    async def finish_restore() -> None:
        restored.set()
        await until(lambda: not runtime.restores.is_restoring("s1"))

    async with started(runtime):
        await until(lambda: runtime.restores.is_restoring("s1"))
        await runtime.held.deliver("s1", agent_send("one"), HeldMessageOrigin.AGENT)

        await assert_stays_until_resume(
            runtime, sent, HeldReason.RESTORE, finish_restore
        )


async def test_a_wake_for_an_idle_session_is_queued_while_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = blocking_runtime(tmp_path, monkeypatch)
    sent = record_blocked_dispatches(runtime, transport, monkeypatch)
    runtime.scheduler.hold()

    await runtime._deliver_wake("s1")
    await settle(runtime)
    assert sent == []
    assert held_texts(runtime.storage, "s1") == [WAKE_INPUT_TEXT]
    runtime.scheduler.resume()
    await settle(runtime)

    assert sent == [WAKE_INPUT_TEXT]


async def test_a_hold_made_while_a_wake_probes_the_pane_queues_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = blocking_runtime(tmp_path, monkeypatch)
    sent = record_blocked_dispatches(runtime, transport, monkeypatch)

    async def hold_during_probe(_session: SessionRecord) -> bool:
        runtime.scheduler.hold()
        return False

    monkeypatch.setattr(transport, "holds_unsubmitted_input", hold_during_probe)
    await runtime._deliver_wake("s1")
    await settle(runtime)

    assert sent == []
    assert held_texts(runtime.storage, "s1") == [WAKE_INPUT_TEXT]


async def test_a_held_queue_does_not_poll_the_pane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = blocking_runtime(tmp_path, monkeypatch)
    record_blocked_dispatches(runtime, transport, monkeypatch)
    await queue_behind_dialog(runtime, transport)
    runtime.scheduler.hold()
    transport.blocked = True

    runtime.held.drain({"s1"})
    await settle(runtime)

    assert not runtime.held._retries


async def test_a_hold_made_while_the_pane_is_probed_stops_the_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = blocking_runtime(tmp_path, monkeypatch)
    sent = record_blocked_dispatches(runtime, transport, monkeypatch)
    await queue_behind_dialog(runtime, transport)

    async def hold_during_probe(_session: SessionRecord) -> bool:
        runtime.scheduler.hold()
        return True

    monkeypatch.setattr(transport, "ready_for_input", hold_during_probe)
    runtime.held.drain({"s1"})
    await settle(runtime)

    assert runtime.scheduler.is_held()
    assert sent == []
    assert held_texts(runtime.storage, "s1") == ["one"]


async def test_explicit_sends_and_releases_work_while_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = blocking_runtime(tmp_path, monkeypatch)
    sent = record_blocked_dispatches(runtime, transport, monkeypatch)
    runtime.scheduler.hold()

    await runtime.handle_input("s1", SessionInputRequest(text="human"))
    await runtime.held.deliver("s1", agent_send("agent"), HeldMessageOrigin.AGENT)
    assert sent == ["human", "agent"]

    await queue_behind_dialog(runtime, transport, "first")
    # A later send stays behind the queued one, keeping their order.
    await runtime.held.deliver("s1", agent_send("second"), HeldMessageOrigin.AGENT)
    await runtime.held.deliver("s1", agent_send("third"), HeldMessageOrigin.AGENT)
    await settle(runtime)
    first = runtime.storage.list_held_messages("s1")[0]

    await runtime.held.release(first.id)
    assert sent[2:] == ["first"]
    await runtime.held.release_all("s1")

    assert sent[2:] == ["first", "second", "third"]
    assert runtime.scheduler.is_held()


# ── API and CLI ──────────────────────────────────────────────────────────────


def build_app(tmp_path: Path) -> tuple[Any, str]:
    app = create_app(Settings(data_dir=tmp_path / "data"))
    return app, app.state.context.tokens.issue().token


async def test_api_reads_holds_and_resumes(tmp_path: Path) -> None:
    app, token = build_app(tmp_path)
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:

        async def call(method: str, path: str) -> dict[str, Any]:
            response = await client.request(method, path, headers=headers)
            assert response.status_code == 200, response.text
            payload: dict[str, Any] = response.json()
            return payload

        running: dict[str, Any] = {
            "held": False,
            "since": None,
            "reason": None,
            "note": None,
            "paused": [],
        }
        assert await call("GET", "/api/scheduler") == {"scheduler": running}

        held = (await call("POST", "/api/scheduler/hold"))["scheduler"]
        assert held["held"] is True
        assert held["reason"] == "command"
        assert held["since"] is not None
        assert held["paused"] == HELD_PAUSES
        assert await call("GET", "/api/scheduler") == {"scheduler": held}
        assert await call("GET", "/api/schedules") == {
            "schedules": [],
            "scheduler": held,
        }
        assert await call("GET", "/api/message-schedules") == {
            "message_schedules": [],
            "scheduler": held,
        }

        resumed = await call("POST", "/api/scheduler/resume")
        assert resumed == {"scheduler": running}


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/scheduler"),
        ("POST", "/api/scheduler/hold"),
        ("POST", "/api/scheduler/resume"),
    ],
)
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer nope"}])
async def test_api_requires_a_token(
    tmp_path: Path, method: str, path: str, headers: dict[str, str]
) -> None:
    app, _ = build_app(tmp_path)
    app.state.context.runtime.scheduler.hold()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.request(method, path, headers=headers)

    assert response.status_code == 401
    assert app.state.context.runtime.scheduler.is_held()


def test_cli_holds_lists_and_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, token = build_app(tmp_path)
    config = tmp_path / "waypoint.yaml"
    config.write_text(f"data_dir: {tmp_path / 'data'}\n", encoding="utf-8")

    def client(settings: Settings, **_: object) -> WaypointClient:
        return WaypointClient(
            settings, token=token, client=TestClient(app, base_url="http://test")
        )

    monkeypatch.setattr("waypoint.cli.WaypointClient", client)

    def run(*args: str) -> dict[str, Any]:
        result = CliRunner().invoke(cli_app, ["--config", str(config), *args])
        assert result.exit_code == 0, result.output
        payload: dict[str, Any] = json.loads(result.stdout)
        return payload

    assert run("schedule", "list")["scheduler"]["held"] is False
    held = run("schedule", "hold")["scheduler"]
    assert held["held"] is True and held["paused"] == HELD_PAUSES
    assert Storage(tmp_path / "data" / "waypoint.db").get_scheduler_state().held
    assert run("schedule", "list") == {"schedules": [], "scheduler": held}
    assert run("schedule", "message", "list") == {
        "message_schedules": [],
        "scheduler": held,
    }
    assert run("schedule", "resume")["scheduler"]["held"] is False
    assert not app.state.context.runtime.scheduler.is_held()
