"""Running ``restore_session``, noting its failures on the session.

Only a restore without a terminal pane is bounded and cancellable: cancelling a
pane relaunch midway orphans its agent."""

import asyncio
import logging
from collections import Counter, defaultdict
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, status

from waypoint.asyncio_tasks import cancel_and_wait
from waypoint.schemas import SessionRecord, SessionStatus

if TYPE_CHECKING:
    from waypoint.runtime import SessionRuntime

log = logging.getLogger("waypoint.restores")

# How long a cancelled restore has to unwind before it is abandoned.
CANCEL_GRACE_SECONDS = 5.0

# Shutdown's grace for a teardown in flight. The supervisor kills the backend 10s
# after asking it to stop, and plugins are still to be shut down.
TEARDOWN_STOP_GRACE_SECONDS = 1.0

RESTORING_DETAIL = "session is still being restored; try again in a moment"

type Restore = Callable[["SessionRuntime", SessionRecord], Coroutine[Any, Any, None]]


class RestoreCancelled(HTTPException):
    """The session is being closed, or the backend is stopping."""

    def __init__(self) -> None:
        super().__init__(status.HTTP_409_CONFLICT, "the restore was cancelled")


@dataclass
class _Restore:
    # Asks for the call to be stopped.
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    # Set once this restore writes nothing more.
    settled: asyncio.Event = field(default_factory=asyncio.Event)
    # The session is being closed, and its closer records the final status.
    superseded: bool = False


class RestoreCoordinator:
    def __init__(self, runtime: "SessionRuntime", timeout_seconds: float) -> None:
        self._runtime = runtime
        self._timeout = timeout_seconds
        # Boot restores, which no request awaits.
        self._boot_tasks: dict[str, asyncio.Task[None]] = {}
        # Bounded restores in flight, and ones a close stopped until it ends.
        self._restoring: dict[str, _Restore] = {}
        # Sessions whose process is being replaced, from before the old one
        # goes, each with the deadline on tearing it down.
        self._restarting: dict[str, asyncio.Timeout] = {}
        # Sessions whose restart has work to do between teardown and restore.
        self._between_processes: set[str] = set()
        # Sessions being closed, which take no new restore.
        self._closing: Counter[str] = Counter()
        # Teardowns in flight, which can outlive the request that began them.
        self._teardowns: dict[str, asyncio.Task[None]] = {}
        # Restarts waiting on one of those, each with the event that stops them.
        self._awaiting_teardown: dict[str, asyncio.Event] = {}
        # Held by the restore whose turn it is in each lane.
        self._lanes: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        # Lanes of an SSH target a restore ran out of time in, where none waits
        # for another.
        self._stalled_lanes: set[str] = set()

    def spawn_boot(self, session_id: str, boot: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(boot, name=f"restore-{session_id}")
        self._boot_tasks[session_id] = task
        task.add_done_callback(lambda _: self._boot_tasks.pop(session_id, None))

    def boot_task(self, session_id: str) -> asyncio.Task[None] | None:
        return self._boot_tasks.get(session_id)

    def is_restoring(self, session_id: str) -> bool:
        return session_id in self._restoring or session_id in self._between_processes

    def holds_sends(self, session_id: str) -> bool:
        """Whether sends queue for the session: it is restoring or about to."""
        return self.is_restoring(session_id) or session_id in self._restarting

    def pauses_delivery(self, session_id: str) -> bool:
        """Whether queued sends wait: the session holds sends or is closing."""
        return self.holds_sends(session_id) or session_id in self._closing

    def require_restored(self, session_id: str) -> None:
        if self.is_restoring(session_id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=RESTORING_DETAIL
            )

    @asynccontextmanager
    async def restarting(
        self, session: SessionRecord
    ) -> AsyncIterator[Callable[[], None]]:
        """Queue sends from before a reattach or settings change tears the old
        process down. The caller holds the session lock, and calls the yielded
        function as the teardown begins, which bounds it like the restore."""
        if not self._is_bounded(session):
            await self._await_earlier_teardown(session.id)
            yield lambda: None
            return
        deadline = asyncio.timeout(None)

        def start_clock() -> None:
            deadline.reschedule(asyncio.get_running_loop().time() + self._timeout)

        self._restarting[session.id] = deadline
        try:
            await self._await_earlier_teardown(session.id)
            async with deadline:
                yield start_clock
        except TimeoutError:
            if not deadline.expired():
                raise
            failure = TimeoutError(f"timed out after {self._timeout:g}s")
            log.error("restart of session %s %s", session.id, failure)
            await self._note_failure(session.id, failure, SessionStatus.ERROR)
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail=str(failure)
            ) from None
        finally:
            self._restarting.pop(session.id, None)

    @asynccontextmanager
    async def closing(self, session_id: str) -> AsyncIterator[None]:
        """Stop the restore in flight and refuse new ones while the block closes
        the session. The block records the final status."""
        self._closing[session_id] += 1
        try:
            # Its restart holds the session lock the close needs.
            if waiting := self._awaiting_teardown.get(session_id):
                waiting.set()
            if entry := self._restoring.get(session_id):
                entry.superseded = True
                await _stop(entry)
            yield
        finally:
            self._closing[session_id] -= 1
            if not self._closing[session_id]:
                del self._closing[session_id]
                # Any entry left is a restore this close stopped.
                self._restoring.pop(session_id, None)

    @contextmanager
    def between_processes(self, session_id: str) -> Iterator[None]:
        """Hold the session as being restored while a restart, its old process
        gone, does what comes before the restore. That work bounds itself, so the
        restart's deadline is lifted."""
        self._disarm(session_id)
        self._between_processes.add(session_id)
        try:
            yield
        finally:
            self._between_processes.discard(session_id)

    def _disarm(self, session_id: str) -> None:
        if deadline := self._restarting.get(session_id):
            deadline.reschedule(None)

    async def tear_down(
        self, session_id: str, teardown: Coroutine[Any, Any, None]
    ) -> None:
        """Await ``teardown`` without cancelling it: one cut short leaves its
        process running and untracked."""
        await asyncio.shield(self._track_teardown(session_id, teardown))

    def begin_tear_down(
        self, session_id: str, teardown: Callable[[], Coroutine[Any, Any, None]]
    ) -> asyncio.Task[None]:
        """Run ``teardown`` once any teardown already running has ended. It is
        tracked, so nothing need await it and ``stop`` gives it its grace."""
        earlier = self._teardowns.get(session_id)
        return self._track_teardown(session_id, _after(earlier, teardown))

    async def tear_down_within_timeout(
        self, session_id: str, teardown: Callable[[], Coroutine[Any, Any, None]]
    ) -> bool:
        """``begin_tear_down``, and wait for it as long as a restore may take.
        ``False`` if it is still to end."""
        task = self.begin_tear_down(session_id, teardown)
        done, _ = await asyncio.wait({task}, timeout=self._timeout)
        if done:
            task.result()
        return bool(done)

    def _track_teardown(
        self, session_id: str, teardown: Coroutine[Any, Any, None]
    ) -> asyncio.Task[None]:
        task = asyncio.create_task(teardown)
        self._teardowns[session_id] = task

        def ended(task: asyncio.Task[None]) -> None:
            # A later teardown may be queued behind this one.
            if self._teardowns.get(session_id) is task:
                del self._teardowns[session_id]
            # A request that stopped waiting cannot report the failure.
            if not task.cancelled() and (failure := task.exception()):
                log.error("stopping session %s failed", session_id, exc_info=failure)

        task.add_done_callback(ended)
        return task

    async def _await_earlier_teardown(self, session_id: str) -> None:
        """Wait for a teardown an earlier request stopped waiting for, so no
        process starts beside the one still going: its adapter has already
        forgotten it."""
        if not (earlier := self._teardowns.get(session_id)):
            return
        stop = self._awaiting_teardown[session_id] = asyncio.Event()
        if session_id in self._closing:
            stop.set()
        try:
            await _wait_for_end(earlier, stop, self._timeout)
        finally:
            del self._awaiting_teardown[session_id]
        if stop.is_set():
            raise RestoreCancelled
        if not earlier.done():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="the previous process is still shutting down",
            )

    async def run(
        self, session: SessionRecord, restore: Restore, lane: str | None = None
    ) -> BaseException | None:
        """Restore ``session``, the record as read before any status write, and
        return the failure noted on it. A restore without a terminal pane first
        waits for the others in its ``lane``.

        Raises ``RestoreCancelled`` when the session is being closed or the
        backend is stopping, and 404 when it has been deleted."""
        if session.id in self._closing:
            raise RestoreCancelled
        if self._runtime.storage.get_session(session.id) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="session not found"
            )
        # The restore has its own bound.
        self._disarm(session.id)
        if self._is_bounded(session):
            return await self._run_bounded(session, restore, lane)
        try:
            await restore(self._runtime, session)
        except Exception as exc:
            log.exception("restore failed for session %s", session.id)
            # The pane may be alive, and an errored pane session cannot
            # relaunch, so the status stands.
            await self._note_failure(session.id, exc, None)
            return exc
        return None

    async def stop(self) -> None:
        """Stop every restore for shutdown, giving each session its status back."""
        await cancel_and_wait(*self._boot_tasks.values())
        await asyncio.gather(*map(_stop, list(self._restoring.values())))
        if self._teardowns:
            _, stuck = await asyncio.wait(
                self._teardowns.values(), timeout=TEARDOWN_STOP_GRACE_SECONDS
            )
            with suppress(Exception):
                await cancel_and_wait(*stuck)

    def _is_bounded(self, session: SessionRecord) -> bool:
        plugin = self._runtime.registry.plugin_for(session)
        return not plugin.capabilities.has_terminal_pane

    async def _run_bounded(
        self, session: SessionRecord, restore: Restore, lane: str | None
    ) -> BaseException | None:
        previous = session
        if previous.status is SessionStatus.STARTING:
            # Left behind by a process that stopped mid-restore.
            previous = previous.model_copy(update={"status": SessionStatus.IDLE})
        self._runtime.storage.update_session(session.id, status=SessionStatus.STARTING)
        entry = _Restore()
        self._restoring[session.id] = entry
        call: asyncio.Task[None] | None = None
        timed_out = False
        try:
            self._runtime._publish_session_state(session.id)
            async with self._lane_turn(lane, entry.stop):
                if not entry.stop.is_set():
                    call = asyncio.create_task(
                        restore(self._runtime, session),
                        name=f"restore-call-{session.id}",
                    )
                    call.add_done_callback(_consume_result)
                    # The bound is on the restore, not on the wait for its turn.
                    await _wait_for_end(call, entry.stop, self._timeout)
                    timed_out = not call.done() and not entry.stop.is_set()
                    if timed_out and lane is not None and session.launch_target_id:
                        self._stalled_lanes.add(lane)
                    if not call.done():
                        await _abandon(call)
            if entry.superseded:
                raise RestoreCancelled
            failure: BaseException | None
            if timed_out:
                failure = TimeoutError(f"timed out after {self._timeout:g}s")
            elif call is None or entry.stop.is_set() or call.cancelled():
                self._write_back(previous)
                raise RestoreCancelled
            else:
                failure = call.exception()
            if failure is None:
                self._write_back(previous)
            else:
                log.error("restore failed for session %s", session.id, exc_info=failure)
                await self._note_failure(session.id, failure, SessionStatus.ERROR)
            return failure
        except asyncio.CancelledError:
            if call is not None:
                await _abandon(call)
            if not entry.superseded:
                self._write_back(previous)
            raise
        finally:
            # A close keeps the entry until it has recorded the final status.
            if not entry.superseded:
                self._restoring.pop(session.id, None)
            entry.settled.set()

    @asynccontextmanager
    async def _lane_turn(
        self, lane: str | None, stop: asyncio.Event
    ) -> AsyncIterator[None]:
        """Hold ``lane`` for the block, once the restores ahead in it are done. A
        stop ends the wait early, so the block checks ``stop`` before it starts.
        In a stalled lane the block runs without it: an SSH target that answers
        nothing would otherwise cost each session in turn the whole time bound."""
        if lane is None:
            yield
            return
        lock = self._lanes[lane]
        turn = asyncio.create_task(lock.acquire())
        try:
            await _wait_for_end(turn, stop, None)
            if lane not in self._stalled_lanes:
                yield
                return
        finally:
            # No await, which a cancellation could cut short. ``cancel`` returns
            # False once the lock is acquired.
            if not turn.cancel():
                lock.release()
        yield

    def _write_back(self, previous: SessionRecord) -> None:
        """Replace the ``starting`` placeholder when the restore wrote no status."""
        current = self._runtime.storage.get_session(previous.id)
        if current is None or current.status is not SessionStatus.STARTING:
            return
        self._runtime.storage.restore_status(previous)
        self._runtime._publish_session_state(previous.id)

    async def _note_failure(
        self,
        session_id: str,
        failure: BaseException,
        new_status: SessionStatus | None,
    ) -> None:
        reason = (
            failure.detail if isinstance(failure, HTTPException) else str(failure)
        ) or type(failure).__name__
        await self._runtime._record_system_event(
            session_id,
            f"Could not restore this session: {reason}. Reconnect to try again.",
            status=new_status,
        )


async def _wait_for_end(
    call: asyncio.Task[Any], stop: asyncio.Event, timeout: float | None
) -> None:
    """Wait until the call ends, a stop is asked for, or ``timeout`` passes."""
    stopping = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait(
            {call, stopping},
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        stopping.cancel()


async def _stop(entry: _Restore) -> None:
    entry.stop.set()
    await entry.settled.wait()


async def _abandon(call: asyncio.Task[None]) -> None:
    call.cancel()
    done, _ = await asyncio.wait({call}, timeout=CANCEL_GRACE_SECONDS)
    if not done:
        log.warning("%s ignored its cancellation; abandoning it", call.get_name())


async def _after(
    earlier: asyncio.Task[None] | None,
    teardown: Callable[[], Coroutine[Any, Any, None]],
) -> None:
    if earlier is not None:
        # It logs its own failure, and ``teardown`` stops the process again.
        with suppress(Exception):
            await earlier
    await teardown()


def _consume_result(call: asyncio.Task[None]) -> None:
    if not call.cancelled():
        call.exception()
