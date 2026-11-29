"""A send that is typed but not submitted fails, and every caller keeps the
message without sending it again on its own."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from test_held import _build, _client, agent_send, make_runtime, make_session
from waypoint.held import UnsentMessageKeptError
from waypoint.runtime import WAKE_INPUT_TEXT, SessionRuntime
from waypoint.schemas import (
    EventKind,
    HeldMessageOrigin,
    HeldMessageRecord,
    HeldReason,
    IdleMessageBatchMode,
    ScheduleCreateRequest,
    ScheduledMessageCreateRequest,
    ScheduledMessageRecord,
    ScheduledMessageStatus,
    ScheduledMessageTrigger,
    SessionInputRequest,
    SessionRecord,
    SessionStatus,
)
from waypoint.transports import InputNotSubmittedError

NOT_SUBMITTED = "the message was typed into the session's input but not submitted"
STILL_HELD = "the session's input still holds an earlier send's text"


class StrandingTransport:
    """A pane whose next send is typed and not submitted, leaving its text in
    the input until something clears it."""

    is_structured = False

    def __init__(self) -> None:
        self.failing = True
        self.stranded = False
        self.blocked = False
        self.sent: list[str] = []
        self.attempts: list[str] = []
        self.during_send: Any = None

    def has_pending_approval(self, session: SessionRecord) -> bool:
        return False

    async def input_blocked(self, session: SessionRecord) -> bool:
        return self.blocked

    async def ready_for_input(self, session: SessionRecord) -> bool:
        return True

    async def holds_unsubmitted_input(self, session: SessionRecord) -> bool:
        return self.stranded

    async def send_input(
        self, session: SessionRecord, text: str, attachments: Any = None
    ) -> None:
        self.attempts.append(text)
        if self.during_send is not None:
            self.during_send()
        if self.stranded:
            raise InputNotSubmittedError(STILL_HELD)
        if self.failing:
            self.stranded = True
            raise InputNotSubmittedError(NOT_SUBMITTED)
        self.sent.append(text)

    def clear(self) -> None:
        """The human clears the input in the Terminal view."""
        self.stranded = False
        self.failing = False


def _setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: SessionStatus | None = None
) -> tuple[SessionRuntime, StrandingTransport]:
    monkeypatch.setattr("waypoint.held.DEFER_RETRY_SECONDS", 0.01)
    runtime = make_runtime(tmp_path)
    runtime.storage.create_session(make_session(runtime.settings, "s1"))
    if status is not None:
        runtime.storage.update_session("s1", status=status)
    transport = StrandingTransport()
    monkeypatch.setattr(runtime, "transport_for", lambda session: transport)
    return runtime, transport


async def _settle(runtime: SessionRuntime) -> None:
    await asyncio.sleep(0.05)
    while runtime.held._tasks:
        await asyncio.gather(*list(runtime.held._tasks))


def _held(runtime: SessionRuntime) -> list[tuple[str, HeldReason]]:
    return [
        (record.text, record.hold_reason)
        for record in runtime.storage.list_held_messages("s1")
    ]


def _notes(runtime: SessionRuntime) -> list[str]:
    return [
        event.text
        for event in runtime.storage.list_events("s1")
        if event.kind is EventKind.SYSTEM_NOTE
    ]


async def test_the_api_returns_the_failure_and_the_transcript_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, auth = _build(tmp_path)
    runtime.storage.create_session(make_session(runtime.settings, "s1"))
    transport = StrandingTransport()
    monkeypatch.setattr(runtime, "transport_for", lambda session: transport)

    async with _client(app) as client:
        response = await client.post(
            "/api/sessions/s1/input", json={"text": "a brief"}, headers=auth
        )

    assert response.status_code == 409
    assert response.json()["detail"] == NOT_SUBMITTED
    assert _notes(runtime) == [f"Message not delivered: {NOT_SUBMITTED}"]
    assert runtime.get_session("s1").status is SessionStatus.IDLE
    assert runtime.storage.list_held_messages("s1") == []


async def test_a_failed_send_leaves_a_status_that_changed_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch, SessionStatus.RUNNING)
    # The running turn ends while the send is still trying.
    transport.during_send = lambda: runtime.storage.update_session(
        "s1", status=SessionStatus.IDLE
    )

    with pytest.raises(InputNotSubmittedError):
        await runtime.handle_input("s1", SessionInputRequest(text="a brief"))

    assert runtime.get_session("s1").status is SessionStatus.IDLE


async def test_an_agent_send_fails_to_its_sender_and_is_not_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, _transport = _setup(tmp_path, monkeypatch)

    with pytest.raises(InputNotSubmittedError) as error:
        await runtime.held.deliver("s1", agent_send("hi"), HeldMessageOrigin.AGENT)

    assert str(error.value.detail) == NOT_SUBMITTED
    assert _held(runtime) == []


async def test_a_released_message_stays_unsent_until_the_human_acts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)
    transport.blocked = True
    await runtime.held.deliver("s1", agent_send("one"), HeldMessageOrigin.AGENT)
    transport.blocked = False
    await _settle(runtime)

    # The drain tried it once, and no later edge tries it again.
    assert transport.attempts == ["one"]
    assert _held(runtime) == [("one", HeldReason.UNSENT)]
    transport.clear()
    runtime.held.drain({"s1"})
    runtime.set_focus("s1", True)
    runtime.set_focus("s1", False)
    await _settle(runtime)
    assert transport.attempts == ["one"]
    assert runtime.storage.auto_held_session_ids() == set()

    [record] = runtime.storage.list_held_messages("s1")
    await runtime.held.release(record.id)

    assert transport.sent == ["one"]
    assert _held(runtime) == []


async def test_an_unsent_message_can_be_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)
    transport.blocked = True
    await runtime.held.deliver("s1", agent_send("one"), HeldMessageOrigin.AGENT)
    transport.blocked = False
    await _settle(runtime)

    [record] = runtime.storage.list_held_messages("s1")
    await runtime.held.cancel(record.id)

    assert _held(runtime) == []


async def test_the_queue_waits_while_the_earlier_text_is_in_the_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)
    transport.blocked = True
    await runtime.held.deliver("s1", agent_send("first"), HeldMessageOrigin.AGENT)
    await runtime.held.deliver("s1", agent_send("second"), HeldMessageOrigin.AGENT)
    transport.blocked = False
    await _settle(runtime)

    assert transport.attempts == ["first"]
    assert _held(runtime) == [
        ("first", HeldReason.UNSENT),
        ("second", HeldReason.DIALOG),
    ]

    # The text goes with no change of the session's state.
    transport.clear()
    await _settle(runtime)

    assert transport.sent == ["second"]
    assert _held(runtime) == [("first", HeldReason.UNSENT)]


async def test_a_refused_send_now_stays_unsent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)
    runtime.set_focus("s1", True)
    held = await runtime.held.deliver("s1", agent_send("one"), HeldMessageOrigin.AGENT)
    transport.stranded = True

    with pytest.raises(InputNotSubmittedError) as error:
        await runtime.held.release(held.id)

    assert str(error.value.detail) == STILL_HELD
    assert _held(runtime) == [("one", HeldReason.UNSENT)]


async def test_a_wake_waits_while_the_earlier_text_is_in_the_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)
    transport.stranded = True

    await runtime._deliver_wake("s1")
    await _settle(runtime)

    assert transport.attempts == []
    assert _held(runtime) == [(WAKE_INPUT_TEXT, HeldReason.IDLE)]
    transport.clear()
    await _settle(runtime)
    assert transport.sent == [WAKE_INPUT_TEXT]


async def test_a_new_wake_revives_an_unsent_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)

    await runtime._deliver_wake("s1")
    assert _held(runtime) == [(WAKE_INPUT_TEXT, HeldReason.UNSENT)]
    transport.clear()
    runtime.storage.update_session("s1", status=SessionStatus.RUNNING)
    await runtime._deliver_wake("s1")
    runtime.storage.update_session("s1", status=SessionStatus.IDLE)
    runtime.held.drain({"s1"})
    await _settle(runtime)

    assert transport.sent == [WAKE_INPUT_TEXT]
    assert _held(runtime) == []


def _due_schedules(
    runtime: SessionRuntime,
) -> tuple[ScheduledMessageRecord, ScheduledMessageRecord]:
    timed = runtime.scheduler.create_message_schedule(
        "s1", ScheduledMessageCreateRequest(text="timed", delay_seconds=0)
    )
    runtime.storage.update_scheduled_message(
        timed.id, scheduled_at=datetime.now(UTC) - timedelta(seconds=1)
    )
    idle = runtime.scheduler.create_message_schedule(
        "s1",
        ScheduledMessageCreateRequest(
            text="idle",
            trigger=ScheduledMessageTrigger.IDLE,
            idle_batch_mode=IdleMessageBatchMode.WITH_PREVIOUS,
        ),
    )
    return timed, idle


async def test_scheduled_and_when_idle_messages_are_kept_unsent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)
    timed, idle = _due_schedules(runtime)

    await runtime.scheduler._fire_due_schedules()

    # The second is refused by the text the first left.
    assert sorted(_held(runtime)) == [
        ("idle", HeldReason.UNSENT),
        ("timed", HeldReason.UNSENT),
    ]
    reasons = {}
    for schedule in (timed, idle):
        record = runtime.storage.get_scheduled_message(schedule.id)
        assert record is not None
        assert record.status is ScheduledMessageStatus.FAILED
        reasons[schedule.text] = record.failure_reason or ""
    assert all("kept in the queue as not sent" in why for why in reasons.values())
    assert any(NOT_SUBMITTED in why for why in reasons.values())
    assert any(STILL_HELD in why for why in reasons.values())

    transport.clear()
    await runtime.scheduler._fire_due_schedules()
    await _settle(runtime)
    assert transport.sent == []


@pytest.mark.parametrize("cron", [None, "0 9 * * *"], ids=["once", "recurring"])
async def test_send_now_keeps_an_unsent_message_and_does_not_fire_it_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cron: str | None
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)
    schedule = runtime.scheduler.create_message_schedule(
        "s1",
        ScheduledMessageCreateRequest(
            text="later",
            delay_seconds=None if cron else 3600,
            cron=cron,
            timezone="UTC" if cron else None,
        ),
    )
    if cron:
        # Due, so sending it now claims the occurrence.
        runtime.storage.update_scheduled_message(
            schedule.id, scheduled_at=datetime.now(UTC) - timedelta(seconds=1)
        )

    with pytest.raises(UnsentMessageKeptError):
        await runtime.scheduler.send_message_now(schedule.id)

    assert _held(runtime) == [("later", HeldReason.UNSENT)]
    record = runtime.storage.get_scheduled_message(schedule.id)
    assert record is not None
    if cron:
        assert record.status is ScheduledMessageStatus.PENDING
        assert record.last_run_status == ScheduledMessageStatus.FAILED.value
        assert record.scheduled_at > datetime.now(UTC)
    else:
        assert record.status is ScheduledMessageStatus.FAILED

    transport.clear()
    await runtime.scheduler._fire_due_schedules()
    assert transport.sent == []


async def test_a_scheduled_launch_names_the_session_its_prompt_did_not_reach(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, _transport = _setup(tmp_path, monkeypatch)
    schedule = runtime.scheduler.create_schedule(
        ScheduleCreateRequest(
            backend="codex",
            cwd=str(tmp_path),
            initial_prompt="start here",
            delay_seconds=3600,
        )
    )

    async def launched(*_: Any, **__: Any) -> SessionRecord:
        return runtime.get_session("s1")

    monkeypatch.setattr(runtime, "create_session", launched)

    await runtime.scheduler._fire(schedule)

    record = runtime.storage.get_schedule(schedule.id)
    assert record is not None
    assert record.initial_prompt == "start here"
    assert f"session s1 launched, but {NOT_SUBMITTED}" in (record.failure_reason or "")


async def test_a_message_the_agent_then_received_is_dropped_from_the_queue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)
    for text in ("line one\nline two", "another message"):
        runtime.set_focus("s1", True)
        held = await runtime.held.deliver(
            "s1", agent_send(text), HeldMessageOrigin.AGENT
        )
        transport.stranded = True
        with pytest.raises(InputNotSubmittedError):
            await runtime.held.release(held.id)
    before = datetime.now(UTC) - timedelta(days=1)

    # A prompt older than the message, or a different one, leaves it.
    await runtime.held.drop_submitted("s1", "line one\nline two", before)
    await runtime.held.drop_submitted("s1", "line one", datetime.now(UTC))
    assert len(_held(runtime)) == 2

    await runtime.held.drop_submitted("s1", "line one\nline two ", datetime.now(UTC))

    assert _held(runtime) == [("another message", HeldReason.UNSENT)]


async def test_only_an_unsent_message_without_attachments_is_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, _transport = _setup(tmp_path, monkeypatch)
    # The control character is never typed, so the prompt lacks it.
    for held_id, reason, attachments in (
        ("focus", HeldReason.FOCUS, []),
        ("attached", HeldReason.UNSENT, ["attachment-1"]),
        ("typed", HeldReason.UNSENT, []),
    ):
        runtime.storage.create_held_message(
            HeldMessageRecord(
                id=held_id,
                session_id="s1",
                origin=HeldMessageOrigin.AGENT,
                text="run\x1b the tests",
                attachments=attachments,
                created_at=datetime.now(UTC),
                hold_reason=reason,
            )
        )

    await runtime.held.drop_submitted("s1", "run the tests", datetime.now(UTC))

    assert [record.id for record in runtime.storage.list_held_messages("s1")] == [
        "focus",
        "attached",
    ]


async def test_a_release_that_a_restart_cut_off_keeps_its_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)
    runtime.set_focus("s1", True)
    held = await runtime.held.deliver("s1", agent_send("one"), HeldMessageOrigin.AGENT)
    # The restart takes the pane, and what was typed into it, mid-send.
    transport.during_send = lambda: monkeypatch.setattr(
        runtime.restores, "pauses_delivery", lambda session_id: True
    )

    with pytest.raises(InputNotSubmittedError):
        await runtime.held.release(held.id)

    assert _held(runtime) == [("one", HeldReason.FOCUS)]


async def test_a_send_now_that_ends_unsent_still_uses_up_the_idle_point(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch, SessionStatus.RUNNING)
    first, second = [
        runtime.scheduler.create_message_schedule(
            "s1",
            ScheduledMessageCreateRequest(
                text=text,
                trigger=ScheduledMessageTrigger.IDLE,
                idle_batch_mode=mode,
            ),
        )
        for text, mode in (
            ("first", IdleMessageBatchMode.WITH_PREVIOUS),
            ("second", IdleMessageBatchMode.NEXT_CYCLE),
        )
    ]

    with pytest.raises(UnsentMessageKeptError):
        await runtime.scheduler.send_message_now(first.id)
    transport.clear()
    runtime.storage.update_session("s1", status=SessionStatus.IDLE)
    await runtime.scheduler._fire_due_schedules()

    waiting = runtime.storage.get_scheduled_message(second.id)
    assert waiting is not None
    assert waiting.status is ScheduledMessageStatus.PENDING
    assert transport.sent == []
