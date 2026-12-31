"""A send that is typed but not submitted fails, and every caller keeps the
message without sending it again on its own."""

import asyncio
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from test_held import (
    BlockingTransport,
    _build,
    _client,
    agent_send,
    make_runtime,
    make_session,
    settle,
)
from waypoint.events import NOT_DELIVERED_KEY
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
    ScheduledMessageStatus,
    ScheduledMessageTrigger,
    SessionInputRequest,
    SessionRecord,
    SessionStatus,
)
from waypoint.transports import InputNotSubmittedError, InputOccupiedError, Leftover

NOT_SUBMITTED = "the message was typed into the session's input but not submitted"
STILL_HELD = "the session's input still holds an earlier send's text"


class StrandingTransport(BlockingTransport):
    """Fails sends, leaving their text in the input, until ``clear``."""

    def __init__(self) -> None:
        super().__init__()
        self.failing = True
        # Whether a failed send removes what it typed.
        self.clears = False
        self.left: str | None = None
        self.sent: list[str] = []
        self.attempts: list[str] = []
        self.during_send: Any = None

    async def send_input(
        self, session: SessionRecord, text: str, attachments: Any = None
    ) -> None:
        self.attempts.append(text)
        if self.during_send is not None:
            self.during_send()
        # As while a real send confirms its submit, other tasks run.
        await asyncio.sleep(0.01)
        if self.stranded:
            if text == self.left:
                raise InputNotSubmittedError(STILL_HELD, Leftover.ALREADY_THERE)
            raise InputOccupiedError(STILL_HELD)
        if self.failing:
            if not self.clears:
                self.stranded, self.left = True, text
            leftover = Leftover.REMOVED if self.clears else Leftover.LEFT
            raise InputNotSubmittedError(NOT_SUBMITTED, leftover)
        self.sent.append(text)

    def clear(self) -> None:
        """The human clears the input in the Terminal view."""
        self.stranded = False
        self.left = None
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
    # Long enough for a deferred retry to run first.
    await asyncio.sleep(0.05)
    await settle(runtime)


def _held(runtime: SessionRuntime) -> list[tuple[str, HeldReason]]:
    return [
        (record.text, record.hold_reason)
        for record in runtime.storage.list_held_messages("s1")
    ]


async def _agent_received(runtime: SessionRuntime, text: str) -> None:
    """The transcript shows the agent took ``text`` just now."""
    runtime.held.drop_submitted("s1", datetime.now(UTC), text.__eq__)
    await settle(runtime)


async def _fire(runtime: SessionRuntime, text: str) -> None:
    """A scheduled message firing."""
    with suppress(UnsentMessageKeptError):
        await runtime.held.deliver(
            "s1", SessionInputRequest(text=text), HeldMessageOrigin.SCHEDULE
        )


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
    message, note = [
        event
        for event in runtime.storage.list_events("s1")
        if event.kind in (EventKind.USER_INPUT, EventKind.SYSTEM_NOTE)
    ]
    assert note.metadata[NOT_DELIVERED_KEY] == message.sequence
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


async def test_an_agent_send_is_refused_for_another_text_and_is_not_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)
    transport.stranded = True

    with pytest.raises(InputOccupiedError):
        await runtime.held.deliver("s1", agent_send("hi"), HeldMessageOrigin.AGENT)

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


@pytest.mark.parametrize("focus", [False, True], ids=["dialog", "focus"])
async def test_a_send_now_refused_for_another_text_keeps_its_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, focus: bool
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)
    runtime.set_focus("s1", focus)
    transport.blocked = not focus
    held = await runtime.held.deliver("s1", agent_send("one"), HeldMessageOrigin.AGENT)
    assert isinstance(held, HeldMessageRecord)
    transport.blocked = False
    transport.stranded = True

    with pytest.raises(InputOccupiedError) as error:
        await runtime.held.release(held.id)

    assert str(error.value.detail) == STILL_HELD
    assert _held(runtime) == [("one", held.hold_reason)]
    transport.clear()
    await _settle(runtime)
    assert transport.sent == ([] if focus else ["one"])


async def test_a_send_now_of_the_text_already_in_the_input_is_unsent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)
    runtime.set_focus("s1", True)
    held = await runtime.held.deliver("s1", agent_send("one"), HeldMessageOrigin.AGENT)
    transport.stranded, transport.left = True, "one"

    with pytest.raises(InputNotSubmittedError):
        await runtime.held.release(held.id)

    assert _held(runtime) == [("one", HeldReason.UNSENT)]
    await _agent_received(runtime, "one")
    assert _held(runtime) == []


async def test_a_message_found_already_in_the_input_is_dropped_on_a_hand_submit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # As after a restart mid-send, which leaves a schedule to fire again.
    runtime, transport = _setup(tmp_path, monkeypatch)
    transport.stranded, transport.left = True, "check CI"
    await _fire(runtime, "check CI")

    await _agent_received(runtime, "check CI")

    assert _held(runtime) == []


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


async def test_a_scheduled_message_refused_for_another_text_waits_for_the_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)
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

    await runtime.scheduler._fire_due_schedules()

    # The first leaves its text in the input, which refuses the second.
    assert sorted(_held(runtime)) == [
        ("idle", HeldReason.IDLE),
        ("timed", HeldReason.UNSENT),
    ]
    failed = runtime.storage.get_scheduled_message(timed.id)
    held = runtime.storage.get_scheduled_message(idle.id)
    assert failed is not None and held is not None
    assert failed.status is ScheduledMessageStatus.FAILED
    assert failed.failure_reason == (
        f"{NOT_SUBMITTED}; this message is kept in the queue as not sent"
    )
    assert held.status is ScheduledMessageStatus.SENT

    transport.clear()
    await _settle(runtime)
    assert transport.sent == ["idle"]
    assert _held(runtime) == [("timed", HeldReason.UNSENT)]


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

    before = datetime.now(UTC)
    with pytest.raises(UnsentMessageKeptError):
        await runtime.scheduler.send_message_now(schedule.id)

    assert _held(runtime) == [("later", HeldReason.UNSENT)]
    record = runtime.storage.get_scheduled_message(schedule.id)
    assert record is not None
    if cron:
        assert record.status is ScheduledMessageStatus.PENDING
        assert record.last_run_status == ScheduledMessageStatus.FAILED.value
        assert record.scheduled_at > before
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
    assert record.failure_reason == f"session s1 launched, but {NOT_SUBMITTED}"


async def test_a_message_the_agent_then_received_is_dropped_from_the_queue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)
    before = datetime.now(UTC) - timedelta(days=1)
    for text in ("first message", "another message"):
        transport.stranded = False
        await _fire(runtime, text)

    # A prompt older than the send, or a different one, leaves them.
    runtime.held.drop_submitted("s1", before, "first message".__eq__)
    await _agent_received(runtime, "something else")
    assert len(_held(runtime)) == 2

    await _agent_received(runtime, "first message")

    assert _held(runtime) == [("another message", HeldReason.UNSENT)]


async def test_a_submit_that_lands_during_the_send_drops_the_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)
    # The transcript shows the prompt before the send has given up.
    transport.during_send = lambda: runtime.held.drop_submitted(
        "s1", datetime.now(UTC), "late".__eq__
    )

    await _fire(runtime, "late")
    await settle(runtime)

    assert _held(runtime) == []


async def test_a_release_that_ends_unsent_is_dropped_on_a_hand_submit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, _transport = _setup(tmp_path, monkeypatch)
    runtime.set_focus("s1", True)
    held = await runtime.held.deliver("s1", agent_send("one"), HeldMessageOrigin.AGENT)
    with pytest.raises(InputNotSubmittedError):
        await runtime.held.release(held.id)

    await _agent_received(runtime, "one")

    assert _held(runtime) == []


async def _release_fails(runtime: SessionRuntime, held_id: str) -> None:
    with pytest.raises(InputNotSubmittedError):
        await runtime.held.release(held_id)


async def test_a_release_that_typed_nothing_keeps_what_the_input_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, _transport = _setup(tmp_path, monkeypatch)
    await _fire(runtime, "check CI")
    [record] = runtime.storage.list_held_messages("s1")
    before = datetime.now(UTC)

    await _release_fails(runtime, record.id)

    [after] = runtime.storage.list_held_messages("s1")
    assert after.stranded_at == record.stranded_at
    assert record.stranded_at is not None and record.stranded_at < before


async def test_a_release_that_cleared_its_text_forgets_the_earlier_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)
    await _fire(runtime, "check CI")
    [record] = runtime.storage.list_held_messages("s1")
    transport.clear()
    transport.failing, transport.clears = True, True

    await _release_fails(runtime, record.id)
    await _agent_received(runtime, "check CI")

    assert _held(runtime) == [("check CI", HeldReason.UNSENT)]


async def test_a_submit_that_lands_during_a_release_drops_the_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)
    runtime.set_focus("s1", True)
    held = await runtime.held.deliver("s1", agent_send("late"), HeldMessageOrigin.AGENT)
    assert isinstance(held, HeldMessageRecord)
    transport.during_send = lambda: runtime.held.drop_submitted(
        "s1", datetime.now(UTC), "late".__eq__
    )

    await _release_fails(runtime, held.id)
    await settle(runtime)

    assert _held(runtime) == []


async def test_a_message_cleared_from_the_input_is_not_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)
    transport.clears = True
    await _fire(runtime, "check CI")

    await _agent_received(runtime, "check CI")

    assert _held(runtime) == [("check CI", HeldReason.UNSENT)]


async def test_sending_one_unsent_copy_leaves_the_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)
    await _fire(runtime, "check CI")
    # The second run finds the first's text in the input and types nothing.
    await _fire(runtime, "check CI")
    first, second = runtime.storage.list_held_messages("s1")
    assert second.hold_reason is HeldReason.UNSENT
    transport.clear()

    await runtime.held.release(first.id)
    await _agent_received(runtime, "check CI")

    assert [record.id for record in runtime.storage.list_held_messages("s1")] == [
        second.id
    ]


async def test_a_revived_wake_is_dropped_on_a_hand_submit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, transport = _setup(tmp_path, monkeypatch)
    await runtime._deliver_wake("s1")
    runtime.storage.update_session("s1", status=SessionStatus.RUNNING)
    await runtime._deliver_wake("s1")
    assert _held(runtime) == [(WAKE_INPUT_TEXT, HeldReason.IDLE)]

    await _agent_received(runtime, WAKE_INPUT_TEXT)
    transport.clear()
    runtime.storage.update_session("s1", status=SessionStatus.IDLE)
    runtime.held.drain({"s1"})
    await _settle(runtime)

    assert _held(runtime) == []
    assert transport.sent == []


async def test_only_a_typed_message_without_attachments_or_a_wake_is_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, _transport = _setup(tmp_path, monkeypatch)
    now = datetime.now(UTC)
    agent, wake = HeldMessageOrigin.AGENT, HeldMessageOrigin.WAKE
    for held_id, origin, reason, attachments, stranded_at in (
        ("never-typed", agent, HeldReason.FOCUS, [], None),
        ("attached", agent, HeldReason.UNSENT, ["attachment-1"], now),
        ("typed", agent, HeldReason.UNSENT, [], now),
        ("wake", wake, HeldReason.FOCUS, [], None),
    ):
        runtime.storage.create_held_message(
            HeldMessageRecord(
                id=held_id,
                session_id="s1",
                origin=origin,
                text="run the tests",
                attachments=attachments,
                created_at=now,
                hold_reason=reason,
                stranded_at=stranded_at,
            )
        )

    # Each prompt drops one.
    await _agent_received(runtime, "run the tests")
    assert len(_held(runtime)) == 3
    for _ in range(2):
        await _agent_received(runtime, "run the tests")

    assert sorted(record.id for record in runtime.storage.list_held_messages("s1")) == [
        "attached",
        "never-typed",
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
