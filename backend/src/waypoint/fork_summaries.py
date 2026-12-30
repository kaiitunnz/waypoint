"""Forks that keep a summary made for them.

Such a fork starts with its source's whole conversation and compacts it, which
makes the summary. ``HeldQueue`` sends the compaction once the agent can take it,
and every other send waits, so nothing reaches the agent while it still knows the
whole conversation. The session's events say how it ended: the compaction's note,
or a turn that ended without one.
"""

import asyncio
import logging
from collections.abc import Coroutine
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from waypoint.backends.base import ForkPoints
from waypoint.context_watch.capabilities import resolve_compaction
from waypoint.events import (
    FORK_FAILED_METHOD,
    FORK_SUMMARY_METHOD,
    NOT_DELIVERED_KEY,
)
from waypoint.schemas import (
    EventKind,
    EventRecord,
    PendingSummary,
    SessionInputRequest,
    SessionRecord,
    SessionStatus,
    ShellInputRequest,
)
from waypoint.transports import InputBlockedError

if TYPE_CHECKING:
    from waypoint.runtime import SessionRuntime

log = logging.getLogger(__name__)

# How long a summary may take before the fork gives up on it.
SUMMARY_DEADLINE = timedelta(minutes=30)
# How long a turn end waits for the compaction's note, which can follow it.
_SETTLE_SECONDS = 3.0
# The waits before the summary is read again: the agent writes it after the note.
_READ_RETRY_SECONDS = (0.5, 1.0, 2.0, 4.0)
_ENDED = frozenset(
    {
        SessionStatus.IDLE,
        SessionStatus.INTERRUPTED,
        SessionStatus.ERROR,
        SessionStatus.EXITED,
    }
)


class SummarizingError(InputBlockedError):
    """A send to a fork whose summary is not made yet."""

    def __init__(self) -> None:
        super().__init__()
        self.detail = "the session is summarizing; send again once it has"


class ForkSummaries:
    def __init__(self, runtime: "SessionRuntime") -> None:
        self._runtime = runtime
        # Sessions waiting, so that events of the others cost nothing.
        self._waiting: set[str] = set()
        self._settling: dict[str, asyncio.TimerHandle] = {}
        self._deadlines: dict[str, asyncio.TimerHandle] = {}
        self._finishing: set[str] = set()
        # The last error a waiting session reported, which says why it failed.
        self._errors: dict[str, str] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._stopped = False

    async def begin(self, session_id: str, source_title: str, command: str) -> None:
        """Hold the fork's sends and send ``command``, which makes its summary."""
        pending = PendingSummary(
            source_title=source_title,
            command=command,
            requested_at=datetime.now(UTC),
        )
        self._store(session_id, pending)
        self._waiting.add(session_id)
        self._arm(session_id, pending)
        await self._runtime.held.enqueue(
            session_id, SessionInputRequest(text=command, submit=True)
        )

    async def start(self) -> None:
        """Pick up the summaries a restart interrupted."""
        for session in self._runtime.storage.list_sessions():
            if (pending := session.pending_summary) is None:
                continue
            self._waiting.add(session.id)
            if self._compacted_since(session, pending.requested_at):
                self._finish(session.id)
            elif self._runtime.registry.capabilities_for(session).has_terminal_pane:
                # The agent runs on in its pane and may still be compacting.
                self._arm(session.id, pending)
            else:
                self._spawn(self.fail(session.id, "Waypoint restarted"))

    async def stop(self) -> None:
        self._stopped = True
        for handle in (*self._settling.values(), *self._deadlines.values()):
            handle.cancel()
        self._settling.clear()
        self._deadlines.clear()
        for task in tuple(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    def holds(self, session: SessionRecord) -> bool:
        return session.pending_summary is not None

    def allows(self, session: SessionRecord, text: str, shell: bool) -> bool:
        """Whether a send may go to the session: any but the summary's own command
        waits for the summary."""
        pending = session.pending_summary
        return pending is None or (not shell and text == pending.command)

    def require_sendable(
        self, session: SessionRecord, request: SessionInputRequest | ShellInputRequest
    ) -> None:
        shell = isinstance(request, ShellInputRequest)
        attachments = None if shell else request.attachments
        if not self.allows(session, request.text, shell) or (
            session.pending_summary is not None and attachments
        ):
            raise SummarizingError()

    def forget(self, session_id: str) -> None:
        self._waiting.discard(session_id)
        self._errors.pop(session_id, None)
        self._cancel_timers(session_id)

    def observe(self, event: EventRecord) -> None:
        """Watch a waiting session's events for how its compaction ended."""
        session_id = event.session_id
        if session_id not in self._waiting or session_id in self._finishing:
            return
        session = self._runtime.storage.get_session(session_id)
        if session is None or (pending := session.pending_summary) is None:
            self.forget(session_id)
            return
        status = event.metadata.get("status")
        if event.kind == EventKind.USER_INPUT:
            if event.text == pending.command and not pending.delivered:
                self._store(session_id, pending.model_copy(update={"delivered": True}))
            return
        if event.kind != EventKind.SYSTEM_NOTE:
            return
        if reason := _reason(event.text):
            self._errors[session_id] = reason
        compaction = resolve_compaction(self._runtime, session)
        if compaction is not None and event.text.startswith(compaction.note):
            self._finish(session_id)
        elif NOT_DELIVERED_KEY in event.metadata:
            self._spawn(self.fail(session_id, event.text.partition(": ")[2]))
        elif status in {SessionStatus.ERROR, SessionStatus.EXITED}:
            self._spawn(self.fail(session_id, "the session ended"))
        elif pending.delivered and status in _ENDED:
            self._settle(session_id)

    async def interrupted(self, session_id: str) -> None:
        """The human stopped the session, which gives up its summary."""
        if session_id in self._waiting:
            await self.fail(session_id, "it was interrupted")

    async def cancelled(self, session_id: str, text: str) -> None:
        """A held message was cancelled; the summary's own ends the wait."""
        session = self._runtime.storage.get_session(session_id)
        if (
            session is not None
            and session.pending_summary is not None
            and text == session.pending_summary.command
        ):
            await self.fail(session_id, "its command was cancelled")

    async def fail(self, session_id: str, reason: str) -> None:
        session = self._runtime.storage.get_session(session_id)
        if session is None or (pending := session.pending_summary) is None:
            self.forget(session_id)
            return
        self._release(session_id)
        await self._runtime.held.drop_queued(session_id, pending.command)
        why = f": {reason}" if reason else ""
        await self._runtime._record_system_event(
            session_id,
            f"The summary could not be made{why}. This session knows the whole "
            f"conversation of “{pending.source_title}”.",
            metadata={"method": FORK_FAILED_METHOD},
        )
        self._runtime.held.kick(session_id)

    def _finish(self, session_id: str) -> None:
        """The compaction ran: show its summary and let the sends go."""
        if session_id in self._finishing:
            return
        self._finishing.add(session_id)
        self._cancel_timers(session_id)
        self._spawn(self._record_summary(session_id))

    async def _record_summary(self, session_id: str) -> None:
        try:
            summary = await self._read_summary(session_id)
            if self._runtime.storage.get_session(session_id) is None:
                return
            if summary:
                await self._runtime._record_system_event(
                    session_id, summary, metadata={"method": FORK_SUMMARY_METHOD}
                )
            self._release(session_id)
            self._runtime.held.kick(session_id)
        finally:
            self._finishing.discard(session_id)

    async def _read_summary(self, session_id: str) -> str | None:
        for wait in (*_READ_RETRY_SECONDS, None):
            session = self._runtime.storage.get_session(session_id)
            if session is None:
                return None
            plugin = self._runtime.registry.plugin_for(session)
            if not isinstance(plugin, ForkPoints):
                return None
            try:
                summary = await plugin.compaction_summary(self._runtime, session)
            except Exception:  # noqa: BLE001
                log.warning("cannot read the summary of %s", session_id, exc_info=True)
                summary = None
            if summary or wait is None:
                return summary
            await asyncio.sleep(wait)
        return None

    def _release(self, session_id: str) -> None:
        self.forget(session_id)
        if self._runtime.storage.get_session(session_id) is not None:
            self._store(session_id, None)

    def _store(self, session_id: str, pending: PendingSummary | None) -> None:
        self._runtime.storage.update_session(session_id, pending_summary=pending)
        self._runtime._publish_session_state(session_id)

    def _compacted_since(self, session: SessionRecord, since: datetime) -> bool:
        compaction = resolve_compaction(self._runtime, session)
        return compaction is not None and any(
            event.ts >= since
            and event.kind == EventKind.SYSTEM_NOTE
            and event.text.startswith(compaction.note)
            for event in self._runtime.storage.list_events(session.id)
        )

    def _settle(self, session_id: str) -> None:
        if session_id in self._settling:
            return

        def fire() -> None:
            self._settling.pop(session_id, None)
            if session_id not in self._finishing:
                reason = self._errors.get(session_id, "")
                self._spawn(self.fail(session_id, reason))

        self._settling[session_id] = asyncio.get_running_loop().call_later(
            _SETTLE_SECONDS, fire
        )

    def _arm(self, session_id: str, pending: PendingSummary) -> None:
        left = pending.requested_at + SUMMARY_DEADLINE - datetime.now(UTC)

        def fire() -> None:
            self._deadlines.pop(session_id, None)
            self._spawn(self.fail(session_id, "it took too long"))

        self._deadlines[session_id] = asyncio.get_running_loop().call_later(
            max(0.0, left.total_seconds()), fire
        )

    def _cancel_timers(self, session_id: str) -> None:
        for handles in (self._settling, self._deadlines):
            if handle := handles.pop(session_id, None):
                handle.cancel()

    def _spawn(self, work: Coroutine[Any, Any, None]) -> None:
        if self._stopped:
            work.close()
            return
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


def _reason(text: str) -> str:
    """What an error note says of why, or ``""`` for any other note."""
    if " failed: " in text:
        reason = text.split(" failed: ", 1)[1]
    elif text.startswith("Error: "):
        reason = text.removeprefix("Error: ")
    else:
        return ""
    reason = reason.strip().rstrip(".")
    return reason[:1].lower() + reason[1:]
