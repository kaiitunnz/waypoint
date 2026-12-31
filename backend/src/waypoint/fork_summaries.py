"""Forks that keep a summary made for them.

Such a fork starts with its source's whole conversation and is sent the agent's
compaction command. One task per fork waits for the compaction's note, or the end
of its turn without one, and notes the summary or that there is none. Nothing is
stored, so a restart in the middle leaves the page without that note.
"""

import asyncio
import logging
from typing import TYPE_CHECKING, NamedTuple

from fastapi import HTTPException

from waypoint import fork_notes
from waypoint.asyncio_tasks import cancel_and_wait
from waypoint.backends.base import CompactionSummary, ForkPoints
from waypoint.backends.events import mark_important
from waypoint.context_watch.capabilities import resolve_compaction
from waypoint.events import (
    FORK_FAILED_METHOD,
    FORK_KEPT_THROUGH_KEY,
    NOT_DELIVERED_KEY,
)
from waypoint.schemas import (
    EventKind,
    EventRecord,
    SessionInputRequest,
    SessionStatus,
)

if TYPE_CHECKING:
    from waypoint.runtime import SessionRuntime

log = logging.getLogger(__name__)

# How long a compaction may take before the fork gives up on its summary.
SUMMARY_DEADLINE_SECONDS = 30 * 60
# How long a turn's end waits for the compaction's note, which can follow it.
_SETTLE_SECONDS = 3.0
# The waits before the summary is read again: the agent writes it after the note.
_READ_RETRY_SECONDS = (0.5, 1.0, 2.0, 4.0)
_GONE = frozenset({SessionStatus.ERROR, SessionStatus.EXITED})
_ENDED = _GONE | {SessionStatus.IDLE, SessionStatus.INTERRUPTED}
_UNREAD = "The summary was made, but Waypoint could not read it."


class _Outcome(NamedTuple):
    # ``None`` once the compaction ran, else why it did not, ``""`` where nothing
    # says.
    why: str | None
    # The sequence the command was taken at, ``None`` where it was not seen.
    sent_at: int | None


class ForkSummaries:
    def __init__(self, runtime: "SessionRuntime") -> None:
        self._runtime = runtime
        self._events: dict[str, asyncio.Queue[EventRecord]] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def observe(self, event: EventRecord) -> None:
        if (queue := self._events.get(event.session_id)) is not None:
            queue.put_nowait(event)

    async def begin(
        self, session_id: str, source_title: str, command: str, end: str | None
    ) -> None:
        """Send a new fork ``command``, which makes its summary, and note how that
        ends. ``end`` says where the fork's conversation stops short of the
        source's, ``None`` where it holds all of it."""
        # A conversation compacted before still holds that summary until the new
        # one is written.
        earlier = await self._compaction_summary(session_id)
        holds = (
            f"the whole conversation of “{source_title}”"
            if end is None
            else f"the conversation of “{source_title}” {end}"
        )
        # Before the send, which can bring the compaction's note with it.
        events = self._events[session_id] = asyncio.Queue()
        try:
            await self._runtime.handle_input(
                session_id, SessionInputRequest(text=command, submit=True)
            )
        except Exception as exc:
            self.forget(session_id)
            why = exc.detail if isinstance(exc, HTTPException) else str(exc)
            await self._note_failure(session_id, holds, str(why))
            return
        self._tasks[session_id] = asyncio.create_task(
            self._follow(session_id, holds, command, events, earlier)
        )

    def forget(self, session_id: str) -> None:
        self._events.pop(session_id, None)
        if task := self._tasks.pop(session_id, None):
            task.cancel()

    async def stop(self) -> None:
        tasks = tuple(self._tasks.values())
        self._tasks.clear()
        self._events.clear()
        await cancel_and_wait(*tasks)

    async def _follow(
        self,
        session_id: str,
        holds: str,
        command: str,
        events: asyncio.Queue[EventRecord],
        earlier: CompactionSummary | None,
    ) -> None:
        try:
            why, sent_at = await self._outcome(session_id, command, events)
            if why is None:
                await self._note_summary(session_id, earlier, sent_at)
            else:
                await self._note_failure(session_id, holds, why)
        finally:
            self._events.pop(session_id, None)
            self._tasks.pop(session_id, None)

    async def _outcome(
        self, session_id: str, command: str, events: asyncio.Queue[EventRecord]
    ) -> _Outcome:
        """Wait for the compaction ``command`` asks for."""
        session = self._runtime.get_session(session_id)
        compaction = resolve_compaction(self._runtime, session)
        assert compaction is not None
        sent_at: int | None = None
        ending = False
        why = ""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + SUMMARY_DEADLINE_SECONDS
        try:
            async with asyncio.timeout_at(deadline) as bound:
                while True:
                    event = await events.get()
                    status = event.metadata.get("status")
                    if event.kind == EventKind.USER_INPUT:
                        if sent_at is None and event.text == command:
                            sent_at = event.sequence
                        continue
                    if event.kind == EventKind.SYSTEM_NOTE:
                        if event.text.startswith(compaction.note):
                            return _Outcome(None, sent_at)
                        if NOT_DELIVERED_KEY in event.metadata:
                            return _Outcome(event.text.partition(": ")[2], sent_at)
                        why = _reason(event.text) or why
                    if status in _GONE:
                        return _Outcome(why or "the session ended", sent_at)
                    # A pane can report itself idle before it takes the command,
                    # or between taking it and starting the compaction.
                    if sent_at is not None and not ending and status in _ENDED:
                        if status == SessionStatus.INTERRUPTED:
                            why = "it was interrupted"
                        ending = True
                        bound.reschedule(loop.time() + _SETTLE_SECONDS)
                    elif ending and status == SessionStatus.RUNNING:
                        ending = False
                        bound.reschedule(deadline)
        except TimeoutError:
            return _Outcome(why if ending else "it took too long", sent_at)

    async def _note_summary(
        self, session_id: str, earlier: CompactionSummary | None, sent_at: int | None
    ) -> None:
        made = await self._read_summary(session_id, earlier)
        metadata = fork_notes.summary_metadata(made is not None and made.keeps_messages)
        # The page starts at this compaction: nothing up to its command is cut at.
        if sent_at is not None:
            metadata[FORK_KEPT_THROUGH_KEY] = sent_at
        await self._runtime._record_system_event(
            session_id, made.text if made else _UNREAD, metadata=metadata
        )

    async def _note_failure(self, session_id: str, holds: str, why: str) -> None:
        because = f": {why}" if why else ""
        await self._runtime._record_system_event(
            session_id,
            f"The summary could not be made{because}. This session knows {holds}.",
            metadata=mark_important({"method": FORK_FAILED_METHOD}),
        )

    async def _read_summary(
        self, session_id: str, earlier: CompactionSummary | None
    ) -> CompactionSummary | None:
        """The summary of the compaction just made, which is not ``earlier``."""
        for wait in (*_READ_RETRY_SECONDS, None):
            made = await self._compaction_summary(session_id)
            if made and (earlier is None or made.text != earlier.text):
                return made
            if wait is not None:
                await asyncio.sleep(wait)
        return None

    async def _compaction_summary(self, session_id: str) -> CompactionSummary | None:
        session = self._runtime.storage.get_session(session_id)
        if session is None:
            return None
        plugin = self._runtime.registry.plugin_for(session)
        if not isinstance(plugin, ForkPoints):
            return None
        try:
            return await plugin.compaction_summary(self._runtime, session)
        except Exception:
            log.warning("cannot read the summary of %s", session_id, exc_info=True)
            return None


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
