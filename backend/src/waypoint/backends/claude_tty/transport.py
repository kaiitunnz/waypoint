"""Transport adapter for the claude_tty (Emulated) transport.

Thin subclass of ``TmuxTransport`` that overrides:

- ``is_structured = True`` — the transcript tailer emits canonical events, so
  the frontend must not fall back to the heuristic raw-terminal view.
- ``interrupt`` sends ``Esc`` instead of ``Ctrl-C``; ``Esc`` is the Claude TUI's
  cancel key and cancels the running generation without terminating the process.
- ``send_input`` moves the session onto the conversation a ``/clear`` starts.
- ``send_input`` and ``resume`` send keystrokes only with the composer drawn,
  since anything that replaces it, recognized or not, would take them.
- ``send_input`` raises ``InputNotSubmittedError`` when it cannot confirm the
  submit, or while an earlier send's text is still in the composer.
- ``has_pending_approval`` / ``respond_to_approval`` — drive tool-permission
  dialogs by pressing the option's digit in the TUI pane, after checking the
  pane still shows what the ask was raised for. Pending state is owned by the
  plugin singleton (``ClaudeTtyPlugin``).
- ``answer_model_dialog`` does the same for a safeguard dialog's card, and
  ``send_input`` first removes the text a stopped turn left in the composer.
- ``switch_model_in_place`` picks a model in the ``/model`` selector for the
  session only, keeping the process.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager, nullcontext, suppress
from enum import Enum, auto
from typing import TYPE_CHECKING

from fastapi import HTTPException, status

from waypoint.attachments import ResolvedAttachment
from waypoint.backends.approvals import is_approve_decision
from waypoint.backends.base import PaneSubmitConfirming, SwitchBackOutcome
from waypoint.backends.claude_code.model_fallback import model_label
from waypoint.backends.claude_code.models import catalogue_model_id
from waypoint.backends.claude_code.pane_input import CLAUDE_PANE_TYPING
from waypoint.backends.claude_tty import model_dialog, model_picker, pane_dialog
from waypoint.backends.claude_tty.dialog_watch import PendingTtyApproval
from waypoint.backends.claude_tty.pane_polls import DEEP_CAPTURE_LINE
from waypoint.backends.events import mark_important
from waypoint.backends.tmux.adapter import TmuxError
from waypoint.backends.tmux.transport import TmuxTransport
from waypoint.schemas import EventRecord, SessionRecord, SessionStatus
from waypoint.transports import (
    CompactionTransport,
    InputBlockedError,
    InputNotSubmittedError,
    InputOccupiedError,
    Leftover,
)

if TYPE_CHECKING:
    from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin
    from waypoint.runtime import SessionRuntime

log = logging.getLogger("waypoint.backends.claude_tty")

# Dialogs where Esc cancels the turn. Esc means something else on the
# trust/model/effort popups, so the retry loop must not target those.
_INTERRUPTIBLE_DIALOGS = frozenset(
    {
        pane_dialog.PaneScreen.APPROVAL,
        pane_dialog.PaneScreen.PLAN,
        pane_dialog.PaneScreen.QUESTION,
        pane_dialog.PaneScreen.MODEL_DIALOG,
    }
)
# A single Esc can lose the TUI's escape-disambiguation race, so confirm the
# dialog left the pane and re-send it a bounded number of times.
_INTERRUPT_ESC_RETRIES = 4
_INTERRUPT_ESC_POLL_SECONDS = 0.3
# Polls for the composer before a send gives up, long enough for a slow remote
# resume to draw it.
_COMPOSER_WAIT_ATTEMPTS = 100
# Polls to confirm a submit; the TUI drops Enters while it turns pasted image
# paths into chips.
_SUBMIT_ATTEMPTS = 30
# The wait between those polls, and between rounds of deletes.
_SUBMIT_POLL_SECONDS = 0.4
# Ctrl+U, which deletes back to the start of a row, then the line break before it.
_DELETE_ROW = b"\x15"
# Deletes sent per round, which empties about 100 rows. Each is framed like a
# typed piece, or the TUI reads the run of them as a paste.
_CLEAR_BATCH = 200
# Rounds before giving up on emptying the composer.
_CLEAR_ROUNDS = 20
# Polls for the composer after an answer stops the turn.
_STOP_WAIT_ATTEMPTS = 20
_NOT_SUBMITTED = "the message was typed into the session's input but not submitted"
_STILL_HELD = (
    "the session's input still holds an earlier send's text; "
    "send or clear it in the Terminal view"
)
_CLEAR_COMMAND = "/clear"
_CLEAR_UNFOLLOWED_NOTE = (
    "Couldn't follow the new conversation started by /clear; "
    "replies after it may not appear here."
)
_TURN_IN_FLIGHT = frozenset({SessionStatus.RUNNING, SessionStatus.WAITING_INPUT})
_IDLE = frozenset({SessionStatus.IDLE, SessionStatus.INTERRUPTED})


def _refused_reply(detail: str) -> HTTPException:
    """A reply to a safeguard dialog that cannot be sent as the pane stands."""
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


class _Clearing(Enum):
    """How an attempt to empty the composer ended."""

    # It deleted what the composer held.
    CLEARED = auto()
    # The composer was empty already: the text had gone out.
    ALREADY_EMPTY = auto()
    # The composer could not be emptied.
    STUCK = auto()


class ClaudeTtyTransport(TmuxTransport):
    is_structured = True
    supports_resume = True
    # The CLI queues /compact until the turn ends.
    compaction = CompactionTransport(queues_during_turn=True)

    def __init__(self, runtime: "SessionRuntime", plugin: "ClaudeTtyPlugin") -> None:
        super().__init__(runtime)
        self._plugin = plugin
        # Sessions whose unreadable pane has been logged.
        self._unreadable: set[str] = set()

    async def send_input(
        self,
        session: SessionRecord,
        text: str,
        attachments: list[ResolvedAttachment] | None = None,
    ) -> None:
        # Before the send, which waits long enough for the tailer to read an
        # earlier interrupt's marker.
        with self._superseding_interrupt(session):
            await super().send_input(session, text, attachments)
        if text.split(maxsplit=1)[:1] != [_CLEAR_COMMAND]:
            return
        if await self._plugin.follow_clear(self._runtime, session.id):
            return
        # The clear's completion record is in the unfollowed transcript, so
        # resolve the turn here, unless a turn was in flight with the /clear
        # queued behind it.
        await self._runtime._record_system_event(
            session.id,
            _CLEAR_UNFOLLOWED_NOTE,
            status=None if session.status in _TURN_IN_FLIGHT else SessionStatus.IDLE,
        )

    async def run_shell_command(self, session: SessionRecord, command: str) -> None:
        """Type ``!`` and the command: the TUI's input takes it into shell mode
        and runs it, or queues it until a running turn ends. The transcript then
        carries the command and its output."""
        await self.send_input(session, f"!{command}")

    async def _await_pane_ready(
        self,
        target: str,
        confirmer: PaneSubmitConfirming,
        *,
        attempts: int = _COMPOSER_WAIT_ATTEMPTS,
        poll_seconds: float = 0.3,
    ) -> None:
        # Never send without the composer: whatever replaced it would take the
        # keystrokes, recognized as a dialog or not.
        for _ in range(attempts):
            snapshot = await self.adapter.capture_snapshot(target)
            if confirmer.pane_shows_blocking_dialog(snapshot):
                raise InputBlockedError()
            if pane_dialog.composer_drawn(snapshot):
                return
            await asyncio.sleep(poll_seconds)
        raise InputBlockedError()

    async def _type_and_submit(
        self,
        session: SessionRecord,
        target: str,
        confirmer: PaneSubmitConfirming,
        payload: str,
        deliver: Callable[[bool], Awaitable[None]],
    ) -> None:
        snapshot = await self.adapter.capture_snapshot(target)
        if (before := pane_dialog.composer_input(snapshot)) is None:
            raise InputBlockedError()
        before = await self._remove_returned_input(
            session, target, confirmer, snapshot, before
        )
        unsubmitted = self._plugin.unsubmitted
        occupied = self._holds_stranded(session.id, before)
        if before.holds_message(payload) or (
            occupied and unsubmitted[session.id] == payload
        ):
            raise InputNotSubmittedError(_STILL_HELD, Leftover.ALREADY_THERE)
        if occupied:
            raise InputOccupiedError(_STILL_HELD)
        # Recorded until a submit or a clear is confirmed, so any other way out
        # leaves the input known to hold the text.
        unsubmitted[session.id] = payload
        try:
            await deliver(False)
            emptied = await self._confirm_submit(
                session.id, target, confirmer, payload, before
            )
        except TmuxError as exc:
            raise InputNotSubmittedError(
                "the message may not have been submitted, and may be partly typed "
                f"into the session's input ({exc}); check the Terminal view",
                Leftover.LEFT,
            ) from exc
        # Under a dialog or panel the text may still be there, which the next read
        # of the composer tells.
        if emptied:
            unsubmitted.pop(session.id, None)

    async def _remove_returned_input(
        self,
        session: SessionRecord,
        target: str,
        confirmer: PaneSubmitConfirming,
        snapshot: str,
        typed: pane_dialog.ComposerInput,
    ) -> pane_dialog.ComposerInput:
        """Delete the text a stopped turn left in the composer, while it holds
        exactly that; what the human has edited there is theirs. ``snapshot`` is
        the pane ``typed`` was read from. Returns what the composer then holds."""
        if (models := self._plugin.model_dialogs(session.id)) is not None:
            await models.settle_before_send(snapshot)
        fresh = self._runtime.storage.get_session(session.id)
        if fresh is None:
            return typed
        returned = fresh.transport_state.get(model_dialog.RETURNED_INPUT_KEY)
        if not isinstance(returned, str):
            return typed
        if typed.fingerprint == returned:
            if await self._clear_composer(target, confirmer) is _Clearing.STUCK:
                raise InputOccupiedError(_STILL_HELD)
            snapshot = await self.adapter.capture_snapshot(target)
            if (cleared := pane_dialog.composer_input(snapshot)) is None:
                raise InputBlockedError()
            typed = cleared
        # Read again: clearing awaited, and the state may have moved on.
        if (fresh := self._runtime.storage.get_session(session.id)) is None:
            return typed
        await self._runtime.update_session_fields(
            session.id,
            transport_state={
                key: value
                for key, value in fresh.transport_state.items()
                if key != model_dialog.RETURNED_INPUT_KEY
            },
        )
        return typed

    async def switch_model_in_place(
        self, session: SessionRecord, target: model_picker.ModelTarget
    ) -> SwitchBackOutcome:
        """Pick ``target``, the chosen model, in the ``/model`` selector for this
        session only, and clear the session's ``fallback_model``. Types nothing
        unless the session is idle at an empty input box, and leaves no selector
        open."""
        pane = self._target(session)
        async with self._input_lock(session):
            fresh = self._runtime.storage.get_session(session.id)
            if fresh is None or fresh.model != target.model:
                return SwitchBackOutcome.NOT_READY
            if fresh.fallback_model is None:
                # A pick ahead of this one in the lock switched back.
                return SwitchBackOutcome.SWITCHED
            try:
                if not await self._ready_to_pick(session.id, pane):
                    return SwitchBackOutcome.NOT_READY
            except TmuxError:
                return SwitchBackOutcome.NOT_READY
            if not await self._pick_model(session.id, pane, target):
                return SwitchBackOutcome.FAILED
            await self._finish_switch_back(session.id, target.model)
            return SwitchBackOutcome.SWITCHED

    async def _pick_model(
        self, session_id: str, pane: str, target: model_picker.ModelTarget
    ) -> bool:
        # Stored before the first key, so a restarted backend knows to close what
        # the pick left open.
        await self._store_pick(session_id, model_picker.pick_names(target, None))
        pressed = False

        async def on_press(row: pane_dialog.ModelRow) -> None:
            nonlocal pressed
            await self._store_pick(
                session_id, model_picker.pick_names(target, row), pressed=True
            )
            pressed = True

        try:
            picked = await model_picker.pick_for_session(
                self.adapter,
                pane,
                target,
                still_idle=lambda: self._is_idle(session_id),
                on_press=on_press,
            )
        except TmuxError:
            picked = False
        if not picked:
            closed = False
            with suppress(TmuxError):
                closed = await model_picker.close(self.adapter, pane)
            # Claude may still report a sent pick key, and records a selector it
            # closed; the tailer drops the marker as it reads either.
            if not (closed or pressed):
                await self._store_pick(session_id, None)
        return picked

    async def _finish_switch_back(self, session_id: str, model: str) -> None:
        """Record that the session runs ``model``, its chosen one, again."""
        session = self._runtime.storage.get_session(session_id)
        if session is None:
            return
        if session.fallback_model is not None:
            await self._runtime.update_session_fields(
                session_id, fallback_model=None, resolved_model=None
            )
        label = model_label(self._runtime, session.backend, model)
        await self._runtime.record_system_event(
            session_id,
            f"Switched back to {label}",
            metadata=mark_important(
                {
                    "method": "model.switch_back",
                    "current_model": catalogue_model_id(model),
                }
            ),
        )

    async def close_interrupted_pick(self, session_id: str) -> None:
        """At boot, finish what a pick this process did not: take the switch the
        pane already reports, else close what the pick left open."""
        session = self._runtime.storage.get_session(session_id)
        if session is None:
            return
        state = session.transport_state.get(model_picker.STATE_KEY)
        if not isinstance(state, dict):
            return
        pane = self._target(session)
        async with self._input_lock(session):
            with suppress(TmuxError):
                if state.get("pressed") and pane_dialog.shows_session_pick(
                    await self.adapter.capture_snapshot(pane), state.get("names", [])
                ):
                    if session.model and session.fallback_model:
                        await self._finish_switch_back(session_id, session.model)
                else:
                    await model_picker.close(self.adapter, pane)
            await self._store_pick(session_id, None)

    def _is_idle(self, session_id: str) -> bool:
        """Whether no turn is running: idle, or stopped by the human."""
        session = self._runtime.storage.get_session(session_id)
        return session is not None and session.status in _IDLE

    async def _ready_to_pick(self, session_id: str, pane: str) -> bool:
        """Whether a command typed now would reach an idle Claude and nothing
        else."""
        if not self._is_idle(session_id):
            return False
        if session_id in self._plugin._pending_approvals:
            return False
        snapshot = await self.adapter.capture_snapshot(pane)
        typed = pane_dialog.composer_input(snapshot)
        if typed is None or not typed.clear:
            return False
        # Forgets an earlier send's text, which an empty box no longer holds.
        self._holds_stranded(session_id, typed)
        return pane_dialog.shows_idle_composer(
            snapshot
        ) and not pane_dialog.shows_blocking_dialog(snapshot)

    async def _store_pick(
        self, session_id: str, names: list[str] | None, *, pressed: bool = False
    ) -> None:
        """Record the names a pick under way may be reported by, and whether the
        key that picks was sent; None clears it."""
        session = self._runtime.storage.get_session(session_id)
        if session is None:
            return
        state = {
            key: value
            for key, value in session.transport_state.items()
            if key != model_picker.STATE_KEY
        }
        if names is not None:
            state[model_picker.STATE_KEY] = {"names": names, "pressed": pressed}
        await self._runtime.update_session_fields(session_id, transport_state=state)

    async def answer_model_dialog(
        self,
        session: SessionRecord,
        card: EventRecord,
        number: int | None,
        on_sent: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """Press the option ``number`` of the card's safeguard dialog, or Esc
        without one, only while the pane still shows that dialog. ``on_sent``
        records the reply before a turn the key stopped is settled, all under the
        input lock so no message is typed meanwhile.

        A refused reply leaves the card: answerable again once the terminal is off
        the popup's text row, or closed once the dialog has gone, by question
        reconciliation where an interrupt cleared it."""
        target = self._target(session)
        async with self._input_lock(session):
            models = self._plugin.model_dialogs(session.id)
            dialog = None
            if models is not None:
                dialog = models.dialog_for(
                    await self.adapter.capture_snapshot(target), card
                ) or models.dialog_for(
                    # A dialog taller than the pane has its title above the screen.
                    await self.adapter.capture_snapshot(target, DEEP_CAPTURE_LINE),
                    card,
                )
            if models is None or dialog is None:
                raise _refused_reply("the terminal no longer shows this question")
            if number is not None and dialog.on_text_row:
                raise _refused_reply(
                    'the terminal is on "Type something else"; '
                    "choose another row there, or cancel the question"
                )
            models.mark_replied(card)
            if number is None:
                await self.adapter.send_bytes(target, b"\x1b")
            else:
                await self.adapter.send_input(target, str(number), submit=False)
            if on_sent is not None:
                await on_sent()
            if number == pane_dialog.MODEL_STOP_OPTION:
                await self._settle_stopped_turn(session, target, models)

    async def _settle_stopped_turn(
        self,
        session: SessionRecord,
        target: str,
        models: model_dialog.ModelDialogWatcher,
    ) -> None:
        for _ in range(_STOP_WAIT_ATTEMPTS):
            await asyncio.sleep(_SUBMIT_POLL_SECONDS)
            snapshot = await self.adapter.capture_snapshot(target)
            if not pane_dialog.shows_idle_composer(snapshot):
                continue
            if text := await models.settle_stopped(snapshot):
                self._runtime.questions.hand_back(session.id, text)
            return
        await self._runtime.update_session_fields(session.id, status=SessionStatus.IDLE)

    async def _confirm_submit(
        self,
        session_id: str,
        target: str,
        confirmer: PaneSubmitConfirming,
        payload: str,
        before: pane_dialog.ComposerInput,
    ) -> bool:
        """Press Enter until the submit is confirmed, else raise
        ``InputNotSubmittedError``. True when the composer was seen empty, False
        when a dialog or panel took its place."""
        entered = False
        for _ in range(_SUBMIT_ATTEMPTS):
            snapshot = await self.adapter.capture_snapshot(target)
            if confirmer.pane_shows_blocking_dialog(snapshot):
                # One that follows an Enter is what the message led to.
                if entered:
                    return False
                raise InputNotSubmittedError(
                    f"{_NOT_SUBMITTED}; a dialog opened first, so check the "
                    "Terminal view",
                    Leftover.LEFT,
                )
            if (typed := pane_dialog.composer_input(snapshot)) is not None:
                if entered and typed.clear:
                    return True
                # A popup would take an Enter as its answer, and a box not yet
                # showing the text would read as submitted. Blank text shows
                # nothing to wait for.
                if entered or typed != before or not payload.strip():
                    await self.adapter.submit(target)
                    entered = True
            await asyncio.sleep(_SUBMIT_POLL_SECONDS)
        if not entered:
            raise InputNotSubmittedError(
                f"{_NOT_SUBMITTED}; it did not show there, so check the Terminal view",
                Leftover.LEFT,
            )
        typed = pane_dialog.composer_input(await self.adapter.capture_snapshot(target))
        # A panel in the composer's place (/status, /help) took the message.
        if typed is None:
            return False
        if typed.clear:
            return True
        # Only input the send found empty is the send's to clear.
        if before.clear:
            match await self._clear_composer(target, confirmer):
                case _Clearing.ALREADY_EMPTY:
                    return True
                case _Clearing.CLEARED:
                    self._plugin.unsubmitted.pop(session_id, None)
                    raise InputNotSubmittedError(
                        f"{_NOT_SUBMITTED}; it was cleared from the input",
                        Leftover.REMOVED,
                    )
        raise InputNotSubmittedError(
            f"{_NOT_SUBMITTED}; send or clear it in the Terminal view", Leftover.LEFT
        )

    async def _clear_composer(
        self, target: str, confirmer: PaneSubmitConfirming
    ) -> _Clearing:
        """Delete what the composer holds."""
        keys = (_DELETE_ROW + CLAUDE_PANE_TYPING.event_separator) * _CLEAR_BATCH
        previous: pane_dialog.ComposerInput | None = None
        stalled = False
        for _ in range(_CLEAR_ROUNDS):
            snapshot = await self.adapter.capture_snapshot(target)
            if confirmer.pane_shows_blocking_dialog(snapshot):
                return _Clearing.STUCK
            if (typed := pane_dialog.composer_input(snapshot)) is None:
                return _Clearing.STUCK
            if typed.clear:
                if previous is None:
                    return _Clearing.ALREADY_EMPTY
                return _Clearing.CLEARED
            # A pane slow to redraw gets one more round before giving up.
            if typed == previous and stalled:
                return _Clearing.STUCK
            stalled = typed == previous
            previous = typed
            await self.adapter.send_bytes(target, keys)
            await asyncio.sleep(_SUBMIT_POLL_SECONDS)
        return _Clearing.STUCK

    def _holds_stranded(
        self, session_id: str, typed: pane_dialog.ComposerInput
    ) -> bool:
        """Whether the text of an unconfirmed send is still in the composer; it
        is forgotten once gone."""
        if (stranded := self._plugin.unsubmitted.get(session_id)) is None:
            return False
        if typed.holds_stranded(stranded):
            return True
        del self._plugin.unsubmitted[session_id]
        return False

    async def holds_unsubmitted_input(self, session: SessionRecord) -> bool:
        # Under the lock: a send still typing has not shown its text.
        async with self._input_lock(session):
            if session.id not in self._plugin.unsubmitted:
                return False
            try:
                snapshot = await self.adapter.capture_snapshot(self._target(session))
            except TmuxError:
                return False
            typed = pane_dialog.composer_input(snapshot)
            return typed is not None and self._holds_stranded(session.id, typed)

    async def resume(self, session: SessionRecord) -> bool:
        # The base's recheck lets through a popup nothing recognizes, so the
        # composer is required of the screen the Enter lands on.
        target = self._target(session)
        async with self._input_lock(session):
            snapshot = await self.adapter.capture_snapshot(target)
            if pane_dialog.shows_blocking_dialog(
                snapshot
            ) or not pane_dialog.composer_drawn(snapshot):
                raise InputBlockedError()
            submits = pane_dialog.composer_holds_input(snapshot)
            # Only an Enter that submits input moves past an interrupt.
            with self._superseding_interrupt(session) if submits else nullcontext():
                await self.adapter.resume(target)
        return submits

    async def interrupt(self, session: SessionRecord) -> None:
        # Esc cancels whatever the pane is showing — including an open
        # permission dialog, which it declines. Drop any pending approval now
        # so ``has_pending_approval`` goes false immediately instead of lingering
        # until the next dialog poll, where a racing ``respond_to_approval``
        # would fire a stray digit at the ready prompt. An AskUserQuestion card
        # stays answerable, its popup dismissed when surfaced; a safeguard
        # dialog's card closes, as the Esc cancels it.
        await self._plugin.drop_pending_approval(
            self._runtime, session.id, "Pending approval cleared by interrupt"
        )
        await self._plugin.close_model_dialogs(
            self._runtime, session.id, "Question closed: cleared by interrupt"
        )
        target = self._target(session)
        # Before the Esc, so the tailer cannot read its marker first. The marker
        # adds no note, for a restart too.
        if expected := self._plugin.expected_interrupt(session.id):
            expected.arm()
        await self.adapter.send_bytes(target, b"\x1b")
        # Retried here: the tailer takes several polls to raise a dialog that
        # outlived its card.
        await self._ensure_dialog_dismissed(target)

    def _superseding_interrupt(
        self, session: SessionRecord
    ) -> AbstractContextManager[None]:
        expected = self._plugin.expected_interrupt(session.id)
        return expected.superseding() if expected else nullcontext()

    async def _ensure_dialog_dismissed(self, target: str) -> None:
        for _ in range(_INTERRUPT_ESC_RETRIES):
            await asyncio.sleep(_INTERRUPT_ESC_POLL_SECONDS)
            try:
                snapshot = await self.adapter.capture_snapshot(target)
            except TmuxError:
                return
            if pane_dialog.classify(snapshot) not in _INTERRUPTIBLE_DIALOGS:
                return
            await self.adapter.send_bytes(target, b"\x1b")

    def has_pending_approval(self, session: SessionRecord) -> bool:
        return session.id in self._plugin._pending_approvals

    def pending_approval_ids(self, session: SessionRecord) -> tuple[str, ...]:
        pending = self._plugin._pending_approvals.get(session.id)
        return (pending.approval_id,) if pending is not None else ()

    async def input_blocked(self, session: SessionRecord) -> bool:
        return self.has_pending_approval(session) or await super().input_blocked(
            session
        )

    async def ready_for_input(self, session: SessionRecord) -> bool:
        try:
            snapshot = await self.adapter.capture_snapshot(self._target(session))
        except TmuxError as exc:
            if session.id not in self._unreadable:
                self._unreadable.add(session.id)
                log.warning("cannot read the pane of %s: %s", session.id, exc)
            return False
        self._unreadable.discard(session.id)
        return pane_dialog.composer_drawn(snapshot)

    async def respond_to_approval(
        self,
        session: SessionRecord,
        decision: str,
        text: str | None,
        approval_id: str | None = None,
    ) -> bool:
        pending = self._plugin._pending_approvals.get(session.id)
        if pending is None or pending.replying:
            return False
        if approval_id is not None and pending.approval_id != approval_id:
            return False

        # Claim the approval before the awaits below, so a concurrent call
        # (double-click, retried POST) short-circuits above rather than sending
        # a second keystroke.
        pending.replying = True
        approve = is_approve_decision(decision)
        try:
            async with self._input_lock(session):
                # A key pressed on a dialog that has moved on would answer a
                # request the human never saw.
                refusal = await self._plugin.reply_refusal(session.id, pending)
                if self._plugin._pending_approvals.get(session.id) is not pending:
                    return False  # interrupted or replaced meanwhile
                if refusal is not None:
                    await self._plugin.refuse_reply(self._runtime, session.id, refusal)
                    return False
                await self._press(session, pending, approve)
                self._plugin.mark_replied(session.id, pending)
        finally:
            pending.replying = False
        if self._plugin._pending_approvals.get(session.id) is pending:
            del self._plugin._pending_approvals[session.id]
        if approve and pending.is_plan:
            # Approving exits plan mode in the TUI; the pressed option already
            # lands the pane in ``restore_mode`` (the pre-plan mode the dialog
            # can express, else default). Mirror it into the stored mode so the
            # badge tracks the binary and a later restart does not relaunch
            # back into plan mode.
            await self._runtime.update_session_fields(
                session.id, permission_mode=pending.restore_mode or "default"
            )
        return True

    async def _press(
        self, session: SessionRecord, pending: PendingTtyApproval, approve: bool
    ) -> None:
        target = self._target(session)
        # The digit alone confirms. An Enter after it would approve whatever
        # dialog the TUI had drawn by then, its "Yes" highlighted.
        if approve:
            await self.adapter.send_input(
                target, str(pending.approve_number), submit=False
            )
        elif pending.decline_number is not None:
            # Decline: send the No-labelled option's digit, never position 2
            # ("allow all this session"). Fall back to Esc if no explicit No.
            await self.adapter.send_input(
                target, str(pending.decline_number), submit=False
            )
        else:
            await self.adapter.send_bytes(target, b"\x1b")
