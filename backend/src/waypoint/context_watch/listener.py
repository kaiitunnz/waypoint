"""The watches in memory, the write listener over them, and the queue it feeds.

``Storage`` calls the listener after every committed write that can change a
session's status, awaiting flag, focus or context usage, from any thread and with
the storage lock held. The listener may only look up, update its mirrors and hand
a session id to the loop: no I/O, no sends, no storage calls that take a lock the
caller does not already hold.
"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from waypoint.context_watch.contracts import WatchRecord
from waypoint.schemas import (
    AWAITING_ANSWER_KEY,
    ContextWatchLevel,
    ContextWatchPhase,
    SessionContextUsage,
    SessionStatus,
)
from waypoint.storage import Storage


@dataclass(slots=True, eq=False)
class Live:
    """A watch in memory. Identity is the generation: a result that comes back to
    a different (or dead) one is dropped."""

    record: WatchRecord
    dead: bool = False
    # A task is sending the watch's messages; the consumer leaves it alone.
    effects_running: bool = False
    # A compact or park command owns the watch; the consumer leaves it alone.
    command_running: bool = False
    timer: asyncio.TimerHandle | None = None
    wake_at: float | None = None

    @property
    def sid(self) -> str:
        return self.record.target_id


@dataclass(slots=True)
class _Roles:
    """What the listener knows about one session id: its watch (as a target), the
    watches it leads, and mirrors of its last written status. The mirrors are
    written only by the listener, in write order, under the storage lock."""

    watch: Live | None = None
    leads: frozenset[str] = frozenset()
    status: SessionStatus | None = None
    gone: bool = False


class WriteIndex:
    def __init__(self, storage: Storage) -> None:
        self._storage = storage
        # Watches by target id; touched only on the loop.
        self.live: dict[str, Live] = {}
        # Read from any thread by the listener: single-key gets only, never
        # iterated. Each ``leads`` set is replaced, not mutated.
        self._roles: dict[str, _Roles] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        # Ids queued for the consumer; touched from any thread, an id is added once
        # per burst.
        self._queued: set[str] = set()
        # Ids the consumer has yet to take; touched only on the loop.
        self._pending: set[str] = set()
        self._wake = asyncio.Event()

    def attach(self, loop: asyncio.AbstractEventLoop) -> None:
        """Start listening. The caller holds ``storage.exclusive()``, so no write
        lands between a mirror being read and the listener being registered."""
        self._loop = loop
        self._storage.session_write_listeners.append(self)

    def detach(self) -> None:
        if self in self._storage.session_write_listeners:
            self._storage.session_write_listeners.remove(self)

    def register(self, live: Live) -> None:
        sid, lead = live.sid, live.record.config.lead_id
        with self._storage.exclusive():
            self.live[sid] = live
            roles = self._roles_for(sid)
            roles.watch = live
            roles.status = self._status_of(sid)
            self.add_lead(lead, sid)

    def unregister(self, live: Live) -> None:
        live.dead = True
        if self.live.get(live.sid) is live:
            del self.live[live.sid]
        roles = self._roles.get(live.sid)
        if roles is not None and roles.watch is live:
            roles.watch = None
            self._prune(live.sid, roles)
        self.remove_lead(live.record.config.lead_id, live.sid)

    def add_lead(self, lead_id: str, target_id: str) -> None:
        with self._storage.exclusive():
            roles = self._roles_for(lead_id)
            roles.leads = roles.leads | {target_id}
            roles.gone = self._gone(lead_id)

    def remove_lead(self, lead_id: str, target_id: str) -> None:
        roles = self._roles.get(lead_id)
        if roles is not None:
            roles.leads = roles.leads - {target_id}
            self._prune(lead_id, roles)

    def lead_gone(self, lead_id: str) -> bool:
        roles = self._roles.get(lead_id)
        return roles.gone if roles is not None else self._gone(lead_id)

    def mark_deleted(self, sid: str) -> None:
        """A session was deleted: the watches it leads have lost their lead."""
        roles = self._roles.get(sid)
        if roles is not None:
            roles.gone = True
            for target in roles.leads:
                self.enqueue(target)

    def _roles_for(self, sid: str) -> _Roles:
        roles = self._roles.get(sid)
        if roles is None:
            roles = self._roles[sid] = _Roles()
        return roles

    def _prune(self, sid: str, roles: _Roles) -> None:
        if roles.watch is None and not roles.leads:
            self._roles.pop(sid, None)

    def _status_of(self, sid: str) -> SessionStatus | None:
        session = self._storage.get_session(sid)
        return None if session is None else session.status

    def _gone(self, sid: str) -> bool:
        return self._status_of(sid) in (None, SessionStatus.EXITED)

    def on_event(self, sid: str, metadata: Mapping[str, Any]) -> None:
        if sid not in self._roles:
            return
        written: dict[str, Any] = {"status": metadata["status"]}
        if metadata.get(AWAITING_ANSWER_KEY):
            written["awaiting_answer"] = True
        self.on_write(sid, written)

    def on_write(self, sid: str, written: Mapping[str, Any]) -> None:
        roles = self._roles.get(sid)
        if roles is None:
            return
        deleted = "deleted" in written
        if deleted or written.get("status") is not None:
            status = (
                SessionStatus.EXITED if deleted else SessionStatus(written["status"])
            )
            gone = status is SessionStatus.EXITED
            if roles.leads and gone != roles.gone:
                roles.gone = gone
                for target in roles.leads:
                    self.queue(target)
            if (live := roles.watch) is not None and (
                deleted
                or status is not roles.status
                or status is SessionStatus.WAITING_INPUT
            ):
                roles.status = status
                if deleted or not _nothing_under_way(live):
                    self.queue(sid)
        if (live := roles.watch) is None or deleted:
            return
        if ("awaiting_answer" in written or "focus" in written) and not (
            _nothing_under_way(live)
        ):
            self.queue(sid)
        if "context_usage" in written and not _cannot_matter(
            live, written["context_usage"]
        ):
            self.queue(sid)

    def queue(self, sid: str) -> None:
        """From any thread: queue an id once per burst."""
        if sid in self._queued:
            return
        self._queued.add(sid)
        loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._mark, sid)
        except RuntimeError:  # the loop is closed
            self._queued.discard(sid)

    def enqueue(self, sid: str) -> None:
        """On the loop: queue an id for the consumer."""
        self._queued.add(sid)
        self._mark(sid)

    def _mark(self, sid: str) -> None:
        self._pending.add(sid)
        self._wake.set()

    async def take(self) -> set[str]:
        """The ids queued since the last call, once there are any."""
        await self._wake.wait()
        self._wake.clear()
        pending, self._pending = self._pending, set()
        return pending

    def claim(self, sid: str) -> None:
        """Called before the session is read, so a write that lands after the
        read queues the id again."""
        self._queued.discard(sid)


def _nothing_under_way(live: Live) -> bool:
    """No threshold alerted, no decision of the lead, no pair: what a target does
    between turns changes nothing a rule reads. Usage still wakes it."""
    st = live.record.state
    return (
        st.cycle is ContextWatchLevel.ARMED
        and st.pair is None
        and live.record.effective_phase().phase is ContextWatchPhase.NORMAL
    )


def _cannot_matter(live: Live, usage: Any) -> bool:
    """A usage reading no rule can act on: far below the first threshold in a
    watch with nothing under way. Any later change that could matter comes with
    its own write, command, result or timer."""
    st = live.record.state
    if (
        st.cycle is not ContextWatchLevel.ARMED
        or live.record.effective_phase().phase is ContextWatchPhase.COMPACTING
        or st.pair is not None
        or not isinstance(usage, SessionContextUsage)
        or not usage.context_window_tokens
    ):
        return False
    return usage.used_tokens / usage.context_window_tokens < live.record.config.first
