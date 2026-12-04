"""The runtime-owned context watch service.

It watches the sessions that carry a watch without polling them. ``Storage``
reports every committed write that can change a session's status, awaiting flag,
focus or context usage; the listener below keeps just enough of the state to tell
a write that matters from one that cannot, and hands the rest to one consumer
task on the loop. The consumer runs the pure state machine (``machine.py``),
persists a watch only when its state changed, publishes the session's state only
when its public summary changed, and runs the machine's effects (messages to the
lead or the target) one at a time per watch. A timer exists for a watch only while
it has a deadline.
"""

import asyncio
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, status

from waypoint.asyncio_tasks import cancel_and_wait
from waypoint.context_watch import machine, texts
from waypoint.context_watch.api_models import (
    ParkLevel,
    WatchActionResult,
    WatchCompaction,
    WatchPrompt,
    WatchStatus,
    WatchUsage,
)
from waypoint.context_watch.capabilities import resolve_compaction, transport_timing
from waypoint.context_watch.contracts import (
    DEFAULT_FIRST,
    DEFAULT_SECOND,
    WatchConfig,
    WatchRecord,
)
from waypoint.context_watch.machine import (
    AlertEffect,
    Observation,
    Plan,
    SendEffect,
    TargetObs,
    UsageObs,
)
from waypoint.schemas import (
    ContextWatchGrounding,
    ContextWatchLevel,
    ContextWatchPhase,
    HeldMessageOrigin,
    HeldMessageRecord,
    SessionContextUsage,
    SessionInputRequest,
    SessionRecord,
    SessionStatus,
)

if TYPE_CHECKING:
    from waypoint.runtime import SessionRuntime

log = logging.getLogger(__name__)

SEND_TIMEOUT_SEC = 120.0
STOP_GRACE_SEC = 3.0
EXITED = SessionStatus.EXITED.value


@dataclass(slots=True, eq=False)
class _Live:
    """A watch in memory. Identity is the generation: a result that comes back to
    a different (or dead) one is dropped."""

    record: WatchRecord
    dead: bool = False
    # An effect task or command owns the watch; the consumer leaves it alone.
    inflight: bool = False
    timer: asyncio.TimerHandle | None = None
    wake_at: float | None = None

    @property
    def sid(self) -> str:
        return self.record.target_id


@dataclass(slots=True)
class _Roles:
    """What the write listener knows about one session id: its watch (as a
    target), the watches it leads, and mirrors of its last written status. The
    mirrors are written only by the listener, in write order, under the storage
    lock."""

    watch: _Live | None = None
    leads: frozenset[str] = frozenset()
    status: str | None = None
    gone: bool = False


class ContextWatchService:
    def __init__(
        self,
        runtime: "SessionRuntime",
        *,
        clock: Callable[[], float] = time.time,
        send_timeout: float = SEND_TIMEOUT_SEC,
        call_later: Callable[..., asyncio.TimerHandle] | None = None,
    ) -> None:
        self._runtime = runtime
        self._clock = clock
        # Schedules a watch's timer; the loop's own unless a test injects one.
        self._call_later = call_later
        self._send_timeout = send_timeout
        self._store = runtime.storage.context_watches
        self._live: dict[str, _Live] = {}
        # Read from any thread by the listener; replaced, never resized in place.
        self._roles: dict[str, _Roles] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        # Ids queued for the consumer. ``_queued`` is touched from any thread (an
        # id is added once per burst); ``_pending`` only on the loop.
        self._queued: set[str] = set()
        self._pending: set[str] = set()
        self._wake = asyncio.Event()
        self._consumer: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._stopping = False

    # ---- lifecycle --------------------------------------------------------------

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stopping = False
        # Under the storage lock, so no write lands between a mirror being read
        # and the listener being registered.
        with self._runtime.storage.exclusive():
            for record in self._store.load_all():
                self._register(_Live(record))
            self._runtime.storage.session_write_listener = self.on_session_write
        for live in self._live.values():
            self._recover(live)
        self._consumer = asyncio.create_task(self._run(), name="context-watch")
        for sid in self._live:
            self._enqueue(sid)

    async def stop(self) -> None:
        """Stop before anything else writes statuses on the way down."""
        self._stopping = True
        storage = self._runtime.storage
        if storage.session_write_listener == self.on_session_write:
            storage.session_write_listener = None
        for live in self._live.values():
            self._cancel_timer(live)
        running = [t for t in self._tasks if not t.done()]
        if running:
            await asyncio.wait(running, timeout=STOP_GRACE_SEC)
        consumer = self._consumer
        self._consumer = None
        await cancel_and_wait(*([consumer] if consumer else []), *self._tasks)
        self._tasks.clear()

    def _recover(self, live: _Live) -> None:
        """Settle a pair a restart interrupted mid-send."""
        if live.record.state.pair is None or not live.record.state.pair.sending:
            return
        now = self._clock()
        obs = self._observe(live)
        if obs is None:
            return
        plan = machine.recover(live.record, obs, now)
        self._persist(live, plan)
        if plan.effects:
            self._start_effects(live, plan.effects)

    # ---- the index and the listener -----------------------------------------------

    def _register(self, live: _Live) -> None:
        sid, lead = live.sid, live.record.config.lead_id
        with self._runtime.storage.exclusive():
            self._live[sid] = live
            roles = self._roles_for(sid)
            roles.watch = live
            roles.status = self._status_of(sid)
            self._add_lead(lead, sid)

    def _unregister(self, live: _Live) -> None:
        live.dead = True
        self._cancel_timer(live)
        if self._live.get(live.sid) is live:
            del self._live[live.sid]
        roles = self._roles.get(live.sid)
        if roles is not None and roles.watch is live:
            roles.watch = None
            self._prune(live.sid, roles)
        self._remove_lead(live.record.config.lead_id, live.sid)

    def _roles_for(self, sid: str) -> _Roles:
        roles = self._roles.get(sid)
        if roles is None:
            roles = self._roles[sid] = _Roles()
        return roles

    def _prune(self, sid: str, roles: _Roles) -> None:
        if roles.watch is None and not roles.leads:
            self._roles.pop(sid, None)

    def _add_lead(self, lead_id: str, target_id: str) -> None:
        with self._runtime.storage.exclusive():
            roles = self._roles_for(lead_id)
            roles.leads = roles.leads | {target_id}
            roles.gone = self._gone(lead_id)

    def _remove_lead(self, lead_id: str, target_id: str) -> None:
        roles = self._roles.get(lead_id)
        if roles is not None:
            roles.leads = roles.leads - {target_id}
            self._prune(lead_id, roles)

    def _status_of(self, sid: str) -> str | None:
        session = self._runtime.storage.get_session(sid)
        return None if session is None else session.status.value

    def _gone(self, sid: str) -> bool:
        return self._status_of(sid) in (None, EXITED)

    def on_session_write(self, sid: str, written: Mapping[str, Any]) -> None:
        """The storage write listener. It may run on any thread with the storage
        lock held: it looks up, updates its mirrors, and hands off."""
        roles = self._roles.get(sid)
        if roles is None:
            return
        deleted = "deleted" in written
        value = written.get("status")
        if deleted or value is not None:
            name = EXITED if deleted else getattr(value, "value", value)
            gone = deleted or name == EXITED
            if roles.leads and gone != roles.gone:
                roles.gone = gone
                for target in roles.leads:
                    self._queue(target)
            live = roles.watch
            if live is not None and (
                deleted or name != roles.status or name == "waiting_input"
            ):
                roles.status = name
                if deleted or not self._nothing_under_way(live):
                    self._queue(sid)
        live = roles.watch
        if live is None or deleted:
            return
        if "awaiting_answer" in written or "focus" in written:
            if not self._nothing_under_way(live):
                self._queue(sid)
        elif "context_usage" in written and not self._cannot_matter(
            live, written["context_usage"]
        ):
            self._queue(sid)

    @staticmethod
    def _nothing_under_way(live: _Live) -> bool:
        """No threshold alerted, no decision of the lead, no pair: what a target
        does between turns changes nothing a rule reads. Usage still wakes it."""
        st = live.record.state
        return (
            st.cycle is ContextWatchLevel.ARMED
            and st.pair is None
            and live.record.effective_phase().phase is ContextWatchPhase.NORMAL
        )

    @staticmethod
    def _cannot_matter(live: _Live, usage: Any) -> bool:
        """A usage reading no rule can act on: far below the first threshold in a
        watch with nothing under way. Any later change that could matter comes
        with its own write, command, result or timer."""
        st = live.record.state
        if (
            st.cycle is not ContextWatchLevel.ARMED
            or live.record.effective_phase().phase is ContextWatchPhase.COMPACTING
            or st.pair is not None
            or not isinstance(usage, SessionContextUsage)
            or not usage.context_window_tokens
        ):
            return False
        return (
            usage.used_tokens / usage.context_window_tokens < live.record.config.first
        )

    def _queue(self, sid: str) -> None:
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

    def _mark(self, sid: str) -> None:
        self._pending.add(sid)
        self._wake.set()

    def _enqueue(self, sid: str) -> None:
        """On the loop: queue an id for the consumer."""
        self._queued.add(sid)
        self._mark(sid)

    # ---- the consumer -----------------------------------------------------------------

    async def _run(self) -> None:
        while not self._stopping:
            await self._wake.wait()
            self._wake.clear()
            pending, self._pending = self._pending, set()
            for sid in pending:
                # Cleared before the session is read, so a write that lands after
                # the read queues the id again.
                self._queued.discard(sid)
                try:
                    self._evaluate(sid)
                except Exception:
                    log.exception("context watch evaluation failed", extra={"id": sid})

    def _evaluate(self, sid: str) -> None:
        live = self._live.get(sid)
        if live is None or live.dead or live.inflight or self._stopping:
            return
        obs = self._observe(live)
        if obs is None:
            self._forget(live)
            return
        now = self._clock()
        plan = machine.evaluate(live.record, obs, now)
        self._persist(live, plan)
        if plan.effects:
            self._start_effects(live, plan.effects)
        self._arm(live, plan.wake_at)

    def _observe(self, live: _Live) -> Observation | None:
        """What the machine reads, from one read of the target."""
        session = self._runtime.storage.get_session(live.sid)
        if session is None:
            return None
        return self._observation(live, session)

    def _observation(self, live: _Live, session: SessionRecord) -> Observation:
        cfg = live.record.config
        timing = transport_timing(self._runtime, session)
        usage = session.context_usage
        usage_obs = (
            UsageObs(
                used_tokens=usage.used_tokens,
                window_tokens=usage.context_window_tokens or 0,
                updated_at=usage.updated_at.timestamp(),
            )
            if usage is not None
            else None
        )
        if cfg.lead_id == live.sid:
            lead_gone = session.status.value == EXITED
        else:
            roles = self._roles.get(cfg.lead_id)
            lead_gone = roles.gone if roles is not None else self._gone(cfg.lead_id)
        return Observation(
            target=TargetObs(
                id=session.id,
                title=session.title,
                status=session.status.value,
                awaiting_answer=session.awaiting_answer,
                focus=session.focus,
                last_event_at=session.last_event_at.timestamp(),
                usage=usage_obs,
                restoring=self._runtime.restores.holds_sends(session.id),
            ),
            lead_gone=lead_gone,
            quiet_sec=timing.quiet_seconds,
            settle_sec=timing.settle_seconds,
        )

    # ---- persistence, publishing and timers -------------------------------------------

    def _persist(self, live: _Live, plan: Plan) -> None:
        if plan.changed:
            self._save(live)

    def _save(self, live: _Live) -> None:
        """Write the watch, and publish the session when its summary changed."""
        if live.dead:
            return
        record = live.record
        record.updated_at = datetime.now(UTC)
        before = self._store.summaries.get(live.sid)
        self._store.save(record)
        if before != self._store.summaries.get(live.sid):
            self._runtime.publish_session_state_only(live.sid)

    def _arm(self, live: _Live, wake_at: float | None) -> None:
        if live.dead or self._loop is None:
            return
        if live.timer is not None and live.wake_at == wake_at:
            return
        self._cancel_timer(live)
        if wake_at is None:
            return
        live.wake_at = wake_at
        schedule = self._call_later or self._loop.call_later
        live.timer = schedule(
            max(0.0, wake_at - self._clock()), self._timer_fired, live
        )

    @staticmethod
    def _cancel_timer(live: _Live) -> None:
        if live.timer is not None:
            live.timer.cancel()
        live.timer = None
        live.wake_at = None

    def _timer_fired(self, live: _Live) -> None:
        live.timer = None
        live.wake_at = None
        if not live.dead and not self._stopping:
            self._enqueue(live.sid)

    def _forget(self, live: _Live) -> None:
        """The target is gone for good: drop the watch and its row."""
        self._unregister(live)
        self._store.delete(live.sid)

    def forget(self, session_id: str) -> None:
        """A session was deleted: drop what the service holds for it."""
        live = self._live.get(session_id)
        if live is not None:
            self._unregister(live)
        roles = self._roles.get(session_id)
        if roles is not None:
            roles.gone = True
            for target in roles.leads:
                self._enqueue(target)

    # ---- effects ------------------------------------------------------------------------

    def _spawn(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _start_effects(
        self, live: _Live, effects: list[AlertEffect | SendEffect]
    ) -> None:
        live.inflight = True
        self._spawn(self._run_effects(live, effects))

    async def _run_effects(
        self, live: _Live, effects: list[AlertEffect | SendEffect]
    ) -> None:
        try:
            for effect in effects:
                if live.dead:
                    return
                try:
                    await self._run_effect(live, effect)
                except Exception as exc:
                    log.exception("context watch effect failed", extra={"id": live.sid})
                    if isinstance(effect, SendEffect):
                        self._abort_send(live, exc)
        finally:
            live.inflight = False
            if not live.dead and not self._stopping:
                self._enqueue(live.sid)

    async def _run_effect(self, live: _Live, effect: AlertEffect | SendEffect) -> None:
        record = live.record
        cfg = record.config
        if isinstance(effect, AlertEffect):
            sent = await self._send(cfg.lead_id, effect.text, live.sid)
            if live.dead:
                return
            now = self._clock()
            if sent is None:
                machine.alert_failed(record, effect, now)
            else:
                machine.alert_sent(record, effect, now, sent)
            self._save(live)
            return
        sent = await self._send(live.sid, effect.text, cfg.lead_id)
        if live.dead:
            return
        obs = self._observe(live)
        now = self._clock()
        if obs is None:
            return
        plan = machine.send_result(record, effect, sent, obs, now)
        self._save(live)
        for follow in plan.effects:
            await self._run_effect(live, follow)

    def _abort_send(self, live: _Live, exc: Exception) -> None:
        """A pair send that failed unexpectedly must not leave the pair marked as
        sending, which nothing would clear."""
        pair = live.record.state.pair
        if live.dead or pair is None or not pair.sending:
            return
        obs = self._observe(live)
        if obs is None:
            self._forget(live)
            return
        plan = machine.fail_sending(
            live.record, obs, self._clock(), f"helper error: {exc!r}"
        )
        self._save(live)
        if plan.effects:
            self._start_effects(live, plan.effects)

    async def _send(self, to: str, text: str, sender: str) -> str | None:
        """Send through the normal agent path. Returns ``delivered``, ``held``,
        ``unknown`` (no answer in time: sent, never resent) or ``None`` (refused)."""
        request = SessionInputRequest(text=text, sender_session_id=sender)
        task = self._spawn(
            self._runtime.held.deliver(to, request, HeldMessageOrigin.AGENT)
        )
        task.add_done_callback(_consume_exception)
        try:
            result = await asyncio.wait_for(asyncio.shield(task), self._send_timeout)
        except TimeoutError:
            if task.done() and not task.cancelled() and task.exception() is not None:
                return None  # the delivery itself timed out: a refusal
            return "unknown"
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.debug(
                "context watch send refused", extra={"to": to, "error": repr(exc)}
            )
            return None
        return "held" if isinstance(result, HeldMessageRecord) else "delivered"

    # ---- commands -----------------------------------------------------------------------

    def _need(self, target_id: str) -> _Live:
        if self._stopping:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "the backend is shutting down"
            )
        live = self._live.get(target_id)
        if live is None:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, f"no context watch for {target_id}"
            )
        return live

    def _require_session(self, session_id: str, role: str) -> SessionRecord:
        session = self._runtime.storage.get_session(session_id)
        if session is None:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, f"{role} session {session_id} not found"
            )
        return session

    @staticmethod
    def _invalid(exc: Exception) -> HTTPException:
        return HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc))

    def get_watch(self, target_id: str) -> WatchStatus:
        return self._status(self._need(target_id))

    def list_watches(self, lead_id: str | None = None) -> list[WatchStatus]:
        return [
            self._status(live)
            for live in self._live.values()
            if lead_id is None or live.record.config.lead_id == lead_id
        ]

    async def start_watch(
        self,
        target_id: str,
        lead_id: str,
        first: float | None = None,
        second: float | None = None,
        handoff: str | None = None,
        prompts: dict[str, str] | None = None,
    ) -> WatchStatus:
        self._require_session(target_id, "target")
        self._require_session(lead_id, "lead")
        if target_id in self._live:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"a context watch for {target_id} already exists",
            )
        try:
            texts.validate_prompts(prompts or {})
            config = WatchConfig(
                lead_id=lead_id,
                first=DEFAULT_FIRST if first is None else first,
                second=DEFAULT_SECOND if second is None else second,
                handoff=handoff or None,
                prompts=prompts or {},
            )
        except ValueError as exc:
            raise self._invalid(exc) from exc
        live = _Live(WatchRecord(target_id=target_id, config=config))
        self._store.save(live.record)
        self._register(live)
        self._runtime.publish_session_state_only(target_id)
        self._enqueue(target_id)
        return self._status(live)

    async def update_watch(
        self,
        target_id: str,
        *,
        lead_id: str | None = None,
        first: float | None = None,
        second: float | None = None,
        handoff: str | None = None,
        handoff_set: bool = False,
        prompts: dict[str, str | None] | None = None,
    ) -> WatchStatus:
        live = self._need(target_id)
        cfg = live.record.config
        data = cfg.model_dump()
        if lead_id is not None:
            self._require_session(lead_id, "lead")
            data["lead_id"] = lead_id
        if first is not None:
            data["first"] = first
        if second is not None:
            data["second"] = second
        if handoff_set:
            data["handoff"] = handoff or None
        merged = cfg.prompts.copy()
        for name, text in (prompts or {}).items():
            if text is None:
                merged.pop(name, None)
            else:
                merged[name] = text
        data["prompts"] = merged
        try:
            texts.validate_prompts(merged)
            new = WatchConfig.model_validate(data)
        except ValueError as exc:
            raise self._invalid(exc) from exc
        if new.lead_id != cfg.lead_id:
            self._remove_lead(cfg.lead_id, target_id)
            live.record.config = new
            self._add_lead(new.lead_id, target_id)
            live.record.state.lead_gone = False
            machine.log_line(
                live.record, self._clock(), f"lead re-pointed to {new.lead_id}"
            )
        else:
            live.record.config = new
        self._save(live)
        self._enqueue(target_id)
        return self._status(live)

    async def set_phase(
        self,
        target_id: str,
        phase: ContextWatchPhase,
        grounding: ContextWatchGrounding | None = None,
    ) -> WatchStatus:
        live = self._need(target_id)
        if phase is ContextWatchPhase.USER_HELD and (
            live.inflight or live.record.state.pair is not None
        ):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"a compaction of {target_id} is in flight; hold the watch once "
                "it has ended",
            )
        machine.write_phase(live.record, phase, self._clock(), grounding)
        self._save(live)
        self._enqueue(target_id)
        return self._status(live)

    async def stop_watch(self, target_id: str) -> None:
        live = self._need(target_id)
        self._unregister(live)
        self._store.delete(target_id)
        self._runtime.publish_session_state_only(target_id)

    # ---- compaction ---------------------------------------------------------------------

    async def compact(
        self,
        target_id: str,
        grounding: ContextWatchGrounding,
        *,
        grounding_only: bool = False,
        own_turn: bool = False,
    ) -> WatchActionResult:
        live = self._need(target_id)
        session = self._require_session(target_id, "target")
        if live.inflight:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"a compaction of {target_id} is already running",
            )
        obs = self._observation(live, session)
        now = self._clock()
        compaction = resolve_compaction(self._runtime, session)
        if (
            refusal := machine.begin_refusal(
                live.record,
                obs,
                now,
                own_turn=own_turn,
                compactable=compaction is not None,
            )
        ) is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, refusal)
        assert compaction is not None and obs.target is not None
        # Claimed before the first await, so a second caller is refused above.
        live.inflight = True
        try:
            if compaction.transport.queues_during_turn:
                return await self._compact_queued(
                    live,
                    obs,
                    compaction.command,
                    grounding,
                    grounding_only=grounding_only,
                    # Read before the first send: it flips the target to running.
                    target_idle=obs.target.at_rest and not own_turn,
                )
            machine.begin_deferred(
                live.record, grounding, now, grounding_only=grounding_only
            )
            self._save(live)
            return WatchActionResult(
                target_id=target_id,
                message=(
                    "compaction follows once this turn ends"
                    if own_turn
                    else f"compaction of {target_id} follows once it is idle"
                ),
            )
        finally:
            live.inflight = False
            if not live.dead:
                self._enqueue(target_id)

    async def _compact_queued(
        self,
        live: _Live,
        obs: Observation,
        command: str,
        grounding: ContextWatchGrounding,
        *,
        grounding_only: bool,
        target_idle: bool,
    ) -> WatchActionResult:
        """A transport that queues ``/compact`` behind a running turn: send it
        now, then the grounding when the target is idle, else once its turn ends."""
        sid, lead = live.sid, live.record.config.lead_id
        result = WatchActionResult(target_id=sid, message="")
        held = False
        if not grounding_only:
            sent = await self._send(sid, command, lead)
            if sent in (None, "unknown"):
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    f"{command} not confirmed (send: {sent}); grounding not scheduled",
                )
            result.compact = sent
            held = sent == "held"
        if live.dead:
            return result
        if held or target_idle:
            machine.stamp_queued_pair(live.record, grounding, self._clock())
            self._save(live)
            text = machine.queued_grounding_text(live.record, grounding, obs)
            sent = await self._send(sid, text, lead)
            if sent is not None:
                result.grounding = sent
                result.message = f"grounding: {sent}"
                if (held or sent == "held") and not live.dead:
                    alert = machine.queued_held_alert(
                        live.record, self._observe(live) or obs, self._clock()
                    )
                    if alert is not None:
                        await self._run_effect(live, alert)
                    self._save(live)
                return result
        if live.dead:
            return result
        machine.begin_after_compact(live.record, grounding, self._clock())
        self._save(live)
        result.message = "the grounding follows once the turn has ended"
        return result

    async def park(self, target_id: str, level: ParkLevel) -> WatchActionResult:
        live = self._need(target_id)
        session = self._require_session(target_id, "target")
        if live.inflight or live.record.state.pair is not None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"a compaction of {target_id} is already running",
            )
        record = live.record
        cfg = record.config
        if session.status.value in ("exited", "error", "interrupted"):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"session {target_id} is {session.status.value} and needs a person first",
            )
        usage = session.context_usage
        pct = (
            usage.used_tokens / usage.context_window_tokens
            if usage and usage.context_window_tokens
            else None
        )
        name = f"park_{level}"
        body = texts.render(
            cfg,
            name,
            pct="" if pct is None else texts.percent(pct),
            notes=texts.notes_phrase(cfg),
            lead=cfg.lead_id,
            target=target_id,
            title=session.title,
        )
        grounding = (
            ContextWatchGrounding.PARK
            if level == "redrive"
            else ContextWatchGrounding.PROCEED
        )
        live.inflight = True
        try:
            sent = await self._send(
                target_id,
                f"[wp-msg from={cfg.lead_id} reply-to={cfg.lead_id}] {body}",
                cfg.lead_id,
            )
            if sent is None:
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    f"the park request to {target_id} was refused",
                )
            if sent == "unknown":
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    f"the park request to {target_id} is not confirmed (send: unknown); "
                    "read its events before sending again",
                )
            if not live.dead:
                machine.write_phase(
                    record, ContextWatchPhase.PARKING, self._clock(), grounding
                )
                self._save(live)
            return WatchActionResult(
                target_id=target_id,
                message=f"park request ({level}): {sent}; phase parking, grounding {grounding.value}",
                park=sent,
            )
        finally:
            live.inflight = False
            if not live.dead:
                self._enqueue(target_id)

    # ---- status ---------------------------------------------------------------------------

    def _status(self, live: _Live) -> WatchStatus:
        record = live.record
        st = record.state
        session = self._runtime.storage.get_session(live.sid)
        usage = None
        compaction = None
        status_name = None
        awaiting = False
        if session is not None:
            status_name = session.status.value
            awaiting = session.awaiting_answer
            cu = session.context_usage
            if cu is not None:
                usage = WatchUsage(
                    used_tokens=cu.used_tokens,
                    context_window_tokens=cu.context_window_tokens,
                    pct=(
                        round(cu.used_tokens / cu.context_window_tokens, 4)
                        if cu.context_window_tokens
                        else None
                    ),
                    updated_at=cu.updated_at,
                )
            found = resolve_compaction(self._runtime, session)
            if found is not None:
                phase_at = record.effective_phase().phase_at
                compaction = WatchCompaction(
                    command=found.command,
                    note=found.note,
                    noted_at=self._store.compaction_noted_at(
                        live.sid, found.note, phase_at
                    ),
                )
        return WatchStatus(
            target_id=live.sid,
            summary=record.summary(),
            config=record.config,
            cycle_id=st.cycle_id,
            level=st.cycle,
            phase=record.effective_phase(),
            pair_running=st.pair is not None,
            lead_gone=st.lead_gone,
            status=status_name,
            awaiting_answer=awaiting,
            usage=usage,
            compaction=compaction,
            prompts=[
                WatchPrompt(
                    name=name,
                    description=prompt.description,
                    placeholders=sorted(prompt.placeholders),
                    overridden=name in record.config.prompts,
                )
                for name, prompt in texts.PROMPTS.items()
            ],
            recent_log=st.log,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )


def _consume_exception(task: "asyncio.Future[Any]") -> None:
    """A send that outlives its timeout must not log 'never retrieved'."""
    if not task.cancelled():
        task.exception()
