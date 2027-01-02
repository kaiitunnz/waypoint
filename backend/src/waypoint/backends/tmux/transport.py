from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import HTTPException, status

from waypoint.asyncio_tasks import cancel_and_wait
from waypoint.attachments import (
    ResolvedAttachment,
    append_attachment_paths,
    pane_attachment_segments,
)
from waypoint.backends.approvals import is_approve_decision
from waypoint.backends.base import (
    InputBox,
    PaneComposerReading,
    PaneInputBoxReading,
    PaneSubmitConfirming,
    PaneTypedInput,
    PaneTypingSpec,
    PaneView,
)
from waypoint.backends.pane_text import strip_ansi
from waypoint.backends.registry import get_registry
from waypoint.backends.tmux.adapter import TmuxError
from waypoint.schemas import (
    SessionInputRequest,
    SessionRecord,
    SessionSource,
)
from waypoint.transports.base import (
    NOT_SUBMITTED,
    STILL_HELD,
    CompactionTransport,
    InputBlockedError,
    InputNotSubmittedError,
    InputOccupiedError,
    Leftover,
    TransportAdapter,
)

if TYPE_CHECKING:
    from waypoint.runtime import SessionRuntime

log = logging.getLogger("waypoint.backends.tmux")

# Bounds for the pre-restart settle wait (flush_before_restart): how long to
# wait overall and how often to poll, and how many consecutive unchanged
# polls count as "settled". Best-effort only — see flush_before_restart.
_FLUSH_SETTLE_TIMEOUT_SECONDS = 8.0
_FLUSH_SETTLE_POLL_SECONDS = 0.3
_FLUSH_SETTLE_STABLE_TICKS = 2

# Between reads of a pane whose input box is not up.
_BOX_POLL_SECONDS = 0.3
# Reads in a row that take a drawn screen with a hidden cursor for a dialog.
_DIALOG_LOOKS = 4
# Reads before giving up on the box, long enough for an agent still launching.
_LAUNCH_LOOKS = 50


def _is_drawn(view: PaneView) -> bool:
    """Whether the screen shows more than an agent still launching does."""
    return sum(bool(strip_ansi(row).strip()) for row in view.rows) > 1


class TmuxTransport(TransportAdapter):
    is_structured = False
    supports_resume = True
    # No reliable idle status, so a watch cannot compact it.
    compaction: CompactionTransport | None = None

    def __init__(self, runtime: SessionRuntime) -> None:
        self._runtime = runtime
        # One write at a time per pane: concurrent sends garble it.
        self._input_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        # What a send typed into an input box and may not have submitted.
        self._left_in_box: dict[str, str] = {}

    @property
    def adapter(self):
        return self._runtime.tmux

    @staticmethod
    def _target(session: SessionRecord) -> str:
        state = session.transport_state
        return state.get("tmux_pane") or state.get("tmux_session") or session.id

    def _input_lock(self, session: SessionRecord) -> asyncio.Lock:
        return self._input_locks[session.id]

    def _confirmer(self, session: SessionRecord) -> PaneSubmitConfirming | None:
        # Resolve the *agent* plugin (by backend), not plugin_for(session),
        # which is transport-keyed and returns this TmuxPlugin for the generic
        # tmux transport — the agent (Claude/Codex/OpenCode) owns the
        # composer-confirmation knowledge.
        plugin = self._runtime.registry.get(session.backend)
        return plugin if isinstance(plugin, PaneSubmitConfirming) else None

    async def send_input(
        self,
        session: SessionRecord,
        text: str,
        attachments: list[ResolvedAttachment] | None = None,
    ) -> None:
        # A raw terminal can't carry binary, so attachments degrade to their
        # host paths appended to the message; the inner CLI reads them itself.
        target = self._target(session)
        confirmer = self._confirmer(session)
        typing_spec = self._typing_spec(session)
        deliver: Callable[[bool], Awaitable[None]]
        if typing_spec is None:
            payload = append_attachment_paths(text, attachments or [])
            deliver = partial(self.adapter.send_input, target, payload)
        else:
            segments = pane_attachment_segments(text, attachments or [])
            payload = "".join(chunk for chunk, _ in segments)
            deliver = partial(self.adapter.type_input, target, segments, typing_spec)
        async with self._input_lock(session):
            await self._send(session, target, payload, deliver, confirmer)

    def _box_reader(self, session: SessionRecord) -> PaneInputBoxReading | None:
        plugin = self._runtime.registry.get(session.backend)
        return plugin if isinstance(plugin, PaneInputBoxReading) else None

    def _composer_reader(self, session: SessionRecord) -> PaneComposerReading | None:
        plugin = self._runtime.registry.get(session.backend)
        return plugin if isinstance(plugin, PaneComposerReading) else None

    def _typing_spec(self, session: SessionRecord) -> PaneTypingSpec | None:
        plugin = self._runtime.registry.get(session.backend)
        return plugin.pane_typing_spec() if isinstance(plugin, PaneTypedInput) else None

    async def _send(
        self,
        session: SessionRecord,
        target: str,
        payload: str,
        deliver: Callable[[bool], Awaitable[None]],
        confirmer: PaneSubmitConfirming | None,
    ) -> None:
        box_reader = self._box_reader(session)
        try:
            if box_reader is not None:
                await self._send_into_box(
                    session.id, target, box_reader, payload, deliver
                )
                return
            if confirmer is None:
                await deliver(True)
                return
            # A reattach/restart relaunches the pane, and the wrapped TUI is
            # still booting when this fires — input sent before the composer
            # exists drops the keystrokes. Wait for it to draw first. This also
            # refuses to send while a modal dialog is open, so the message is
            # never sent (and Enter'd) into an approval/trust prompt.
            await self._await_pane_ready(target, confirmer)
            await self._type_and_submit(session, target, confirmer, payload, deliver)
        except TmuxError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc

    async def _find_box(
        self, target: str, box_reader: PaneInputBoxReading
    ) -> InputBox | None:
        """The pane's input box once it shows one, or None where it shows a
        dialog, or no box in time."""
        dialog_looks = 0
        for _ in range(_LAUNCH_LOOKS):
            view = await self.adapter.pane_view(target)
            if (box := box_reader.pane_input_box(view)) is not None:
                return box
            # A dialog of choices hides the cursor. A screen that shows it may be
            # a launching agent's, and is waited out.
            hidden = not view.cursor_visible and _is_drawn(view)
            dialog_looks = dialog_looks + 1 if hidden else 0
            if dialog_looks == _DIALOG_LOOKS:
                break
            await asyncio.sleep(_BOX_POLL_SECONDS)
        return None

    async def _send_into_box(
        self,
        session_id: str,
        target: str,
        box_reader: PaneInputBoxReading,
        payload: str,
        deliver: Callable[[bool], Awaitable[None]],
    ) -> None:
        if await self._find_box(target, box_reader) is not InputBox.MESSAGE:
            raise InputBlockedError()
        if (left := self._left_in_box.get(session_id)) is not None:
            if not await self._forget_if_gone(session_id, target, box_reader):
                # Typing now would send both as one message.
                if left == payload:
                    raise InputNotSubmittedError(STILL_HELD, Leftover.ALREADY_THERE)
                raise InputOccupiedError(STILL_HELD)
        # Recorded until an Enter goes in, so any other way out leaves the box
        # known to hold the text.
        self._left_in_box[session_id] = payload
        await deliver(False)
        if not await self._submit_confirmed(target, box_reader, payload):
            raise InputNotSubmittedError(
                f"{NOT_SUBMITTED}; a dialog opened first, so check the Terminal view",
                Leftover.LEFT,
            )
        self._left_in_box.pop(session_id, None)

    async def _forget_if_gone(
        self, session_id: str, target: str, box_reader: PaneInputBoxReading
    ) -> bool:
        """Whether the text a send left in the box is gone from it, which forgets
        it."""
        snapshot = await self.adapter.capture_snapshot(target)
        left = self._left_in_box[session_id]
        if not box_reader.confirm_pane_submit(snapshot, left):
            return False
        del self._left_in_box[session_id]
        return True

    async def _may_enter(
        self,
        target: str,
        confirmer: PaneSubmitConfirming | PaneInputBoxReading,
        sent_text: str,
    ) -> bool:
        """Whether an Enter now submits ``sent_text``, and answers no dialog."""
        if not isinstance(confirmer, PaneInputBoxReading):
            return not confirmer.pane_shows_blocking_dialog(
                await self.adapter.capture_snapshot(target)
            )
        match await self._find_box(target, confirmer):
            case InputBox.MESSAGE:
                return True
            case InputBox.SHELL:
                # Typing a leading ``!`` is what turns the box to shell mode.
                return sent_text.lstrip().startswith("!")
            case None:
                return False

    async def _type_and_submit(
        self,
        session: SessionRecord,
        target: str,
        confirmer: PaneSubmitConfirming,
        payload: str,
        deliver: Callable[[bool], Awaitable[None]],
    ) -> None:
        # Some TUIs drop the submit Enter while still ingesting input (the Claude
        # TUI does while loading an image pasted by path), so submit separately
        # and retry.
        await deliver(False)
        await self._submit_confirmed(target, confirmer, payload)

    async def _await_pane_ready(
        self,
        target: str,
        confirmer: PaneSubmitConfirming,
        *,
        attempts: int = 20,
        poll_seconds: float = 0.3,
    ) -> None:
        # Poll until the composer is drawn so the paste lands in it rather than
        # the boot screen. Checked before sleeping so an already-ready pane (the
        # common case — sending to a live session) costs one snapshot and no
        # delay. Bounded; if the TUI never reports ready, fall through and send
        # anyway rather than block the request indefinitely.
        for _ in range(attempts):
            snapshot = await self.adapter.capture_snapshot(target)
            # Never paste/Enter into a modal dialog — that would select an
            # option (e.g. approve a tool or accept a trust prompt). Surface it
            # so the caller responds to the dialog instead of bulldozing it.
            if confirmer.pane_shows_blocking_dialog(snapshot):
                raise InputBlockedError()
            if confirmer.pane_ready_for_input(snapshot):
                return
            await asyncio.sleep(poll_seconds)

    async def _submit_confirmed(
        self,
        target: str,
        confirmer: PaneSubmitConfirming | PaneInputBoxReading,
        sent_text: str,
        *,
        attempts: int = 30,
        poll_seconds: float = 0.4,
    ) -> bool:
        # Re-send Enter until the composer reports cleared. Submit before
        # confirming so at least one Enter always lands (a snapshot taken right
        # after the paste can transiently read as empty before the text renders,
        # which would otherwise end the loop having sent nothing). Stop on the
        # first confirmed submit so a landed keystroke is never followed by a
        # stray one. Before each Enter, bail if a modal dialog is on screen — the
        # message already submitted and opened one (or one raced in), and an
        # Enter would select an option (e.g. approve a tool). Bounded; if the TUI
        # never confirms, leave the input rather than spamming keystrokes.
        #
        # The budget (attempts × poll) must outlast the wrapped TUI's paste
        # ingestion: the Claude TUI converts pasted image paths into ``[Image
        # #N]`` chips asynchronously and *drops* the submit Enter for the whole
        # window (the keystrokes are discarded, not queued), which on a
        # cold-booting session with several large images can run well past the
        # first few seconds. A budget too short here gives up mid-ingestion and
        # strands the message in the composer until the next send re-triggers it
        # — the original "first message with attachments never sends" bug. ~12s
        # comfortably covers observed ingestion; the loop still exits the instant
        # the composer clears, so the common (fast) case is unchanged.
        #
        # Returns whether any Enter went in.
        entered = False
        for _ in range(attempts):
            if not await self._may_enter(target, confirmer, sent_text):
                break
            await self.adapter.submit(target)
            entered = True
            await asyncio.sleep(poll_seconds)
            if confirmer.confirm_pane_submit(
                await self.adapter.capture_snapshot(target), sent_text
            ):
                break
        return entered

    async def interrupt(self, session: SessionRecord) -> None:
        await self.adapter.interrupt(self._target(session))

    async def flush_before_restart(self, session: SessionRecord) -> None:
        """Best-effort wait for the just-interrupted turn to settle before
        the account-profile switch tears down this session's pane.

        A scraped pane has no structured turn-end event, so this polls the
        strongest available proxy until it stops changing for
        ``_FLUSH_SETTLE_STABLE_TICKS`` consecutive polls: the wrapped agent's
        native transcript artifact's mtime, when one is already on disk (the
        artifact is exactly what the resume needs, so waiting on it directly
        beats a generic idle guess). Falls back to the pane's captured
        content length when no artifact exists yet — a not-yet-persisted
        first turn has no thread id to look up — or the session is remote (an
        artifact stat there is an SSH round trip per poll tick; the tmux pane
        itself is always local, even for a remote session — it's a local pane
        running ``ssh ... <agent CLI>`` — so capturing it never leaves this
        host).

        Bounded by a timeout; on timeout this logs and returns rather than
        raising. Fail-before-destroy is enforced by the transcript step
        (``ensure_thread_available``) later in the switch, not here — a pane
        that never settles must not block or abort the switch, since the
        switch already tolerates resuming a partially-written thread.
        """
        target = self._target(session)
        artifact_path = self._settle_artifact_path(session)

        async def _read_signal() -> float | int | None:
            if artifact_path is not None:
                try:
                    return artifact_path.stat().st_mtime
                except OSError:
                    return None
            try:
                snapshot = await self.adapter.capture_snapshot(target)
            except TmuxError:
                return None
            return len(snapshot)

        loop = asyncio.get_running_loop()
        deadline = loop.time() + _FLUSH_SETTLE_TIMEOUT_SECONDS
        previous: float | int | None = None
        stable_ticks = 0
        while True:
            current = await _read_signal()
            if previous is not None and current == previous:
                stable_ticks += 1
                if stable_ticks >= _FLUSH_SETTLE_STABLE_TICKS:
                    return
            else:
                stable_ticks = 0
            previous = current
            if loop.time() >= deadline:
                log.info(
                    "tmux flush-before-restart settle timed out; proceeding",
                    extra={"session_id": session.id},
                )
                return
            await asyncio.sleep(_FLUSH_SETTLE_POLL_SECONDS)

    def _settle_artifact_path(self, session: SessionRecord) -> Path | None:
        """The wrapped agent's on-disk transcript artifact to watch for the
        settle signal, or ``None`` when there isn't one to watch yet (falls
        back to pane-idle) — see ``flush_before_restart``.
        """
        if session.launch_target_id is not None:
            return None
        registry = get_registry()
        if not registry.has_backend(session.backend):
            return None
        agent = registry.get(session.backend)
        config_dir_key = agent.capabilities.config_dir_env_var
        config_dir = session.launch_env.get(config_dir_key) if config_dir_key else None
        artifacts = agent.native_thread_artifacts(session, config_dir)
        return artifacts[0] if artifacts else None

    async def resume(self, session: SessionRecord) -> bool:
        target = self._target(session)
        confirmer = self._confirmer(session)
        reader = self._composer_reader(session)
        box_reader = self._box_reader(session)
        submits = False
        async with self._input_lock(session):
            if box_reader is not None:
                view = await self.adapter.pane_view(target)
                if box_reader.pane_input_box(view) is not InputBox.MESSAGE:
                    raise InputBlockedError()
            if confirmer is not None or reader is not None:
                snapshot = await self.adapter.capture_snapshot(target)
                # Recheck the screen the Enter lands on: a dialog may have opened
                # since the runtime's guard.
                if confirmer is not None and confirmer.pane_shows_blocking_dialog(
                    snapshot
                ):
                    raise InputBlockedError()
                submits = reader is not None and reader.pane_composer_holds_input(
                    snapshot
                )
            await self.adapter.resume(target)
        return submits

    async def terminate(self, session: SessionRecord) -> None:
        target = self._target(session)
        self._left_in_box.pop(session.id, None)
        with suppress(TmuxError):
            await self.adapter.stop_pipe(target)
        tmux_session = session.transport_state.get("tmux_session")
        if session.source == SessionSource.MANAGED and tmux_session:
            with suppress(TmuxError):
                await self.adapter.kill_session(tmux_session)
        monitor = self._runtime.monitor_tasks.pop(session.id, None)
        if monitor is not None:
            with suppress(Exception):
                await cancel_and_wait(monitor)

    async def respond_to_approval(
        self,
        session: SessionRecord,
        decision: str,
        text: str | None,
        approval_id: str | None = None,
    ) -> bool:
        mapped = "y" if is_approve_decision(decision) else "n"
        reply = text or mapped
        await self._runtime.handle_input(
            session.id, SessionInputRequest(text=reply, submit=True)
        )
        await self._runtime._record_system_event(
            session.id, f"Approval response sent: {mapped}"
        )
        return True

    def has_pending_approval(self, session: SessionRecord) -> bool:
        return False

    async def input_blocked(self, session: SessionRecord) -> bool:
        box_reader = self._box_reader(session)
        confirmer = self._confirmer(session)
        target = self._target(session)
        try:
            if box_reader is not None:
                view = await self.adapter.pane_view(target)
                match box_reader.pane_input_box(view):
                    case InputBox.MESSAGE:
                        return False
                    case None if not _is_drawn(view):
                        # Still launching: the send waits for the box.
                        return False
                box = await self._find_box(target, box_reader)
                return box is not InputBox.MESSAGE
            if confirmer is None:
                return False
            snapshot = await self.adapter.capture_snapshot(target)
        except TmuxError:
            return False
        return confirmer.pane_shows_blocking_dialog(snapshot)

    async def ready_for_input(self, session: SessionRecord) -> bool:
        if (box_reader := self._box_reader(session)) is None:
            return True
        try:
            view = await self.adapter.pane_view(self._target(session))
        except TmuxError:
            return False
        return box_reader.pane_input_box(view) is InputBox.MESSAGE

    async def holds_unsubmitted_input(self, session: SessionRecord) -> bool:
        if (box_reader := self._box_reader(session)) is None:
            return False
        # Under the lock: a send still typing has not shown its text.
        async with self._input_lock(session):
            if session.id not in self._left_in_box:
                return False
            target = self._target(session)
            try:
                view = await self.adapter.pane_view(target)
                # Without the box there is no telling whether it has gone.
                if box_reader.pane_input_box(view) is not InputBox.MESSAGE:
                    return True
                return not await self._forget_if_gone(session.id, target, box_reader)
            except TmuxError:
                return False
