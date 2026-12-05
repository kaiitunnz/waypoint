"""The runtime-owned context watch service.

It watches the sessions that carry a watch without polling them. The write
listener (``listener.py``) hands it the sessions whose writes may matter; one
consumer task runs the pure state machine (``machine.py``) for each, persists a
watch only when its state changed, publishes the session's state only when its
public summary changed, and runs the machine's effects (messages to the lead or
the target) one at a time per watch. A timer exists for a watch only while it
has a deadline.
"""

import asyncio
import logging
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, status

from waypoint.asyncio_tasks import cancel_and_wait
from waypoint.context_watch import machine, texts
from waypoint.context_watch.api_models import (
    WatchActionResult,
    WatchCompaction,
    WatchStatus,
    build_status,
)
from waypoint.context_watch.capabilities import DEFAULT_TRANSPORT, resolve_compaction
from waypoint.context_watch.contracts import (
    DEFAULT_FIRST,
    DEFAULT_SECOND,
    WatchConfig,
    WatchRecord,
)
from waypoint.context_watch.listener import Live, WriteIndex
from waypoint.context_watch.machine import (
    AlertEffect,
    Effect,
    Observation,
    Plan,
    SendEffect,
    TargetObs,
    UsageObs,
)
from waypoint.schemas import (
    ContextWatchGrounding,
    ContextWatchParkLevel,
    ContextWatchPhase,
    HeldMessageOrigin,
    HeldMessageRecord,
    SessionInputRequest,
    SessionRecord,
    SessionStatus,
)

if TYPE_CHECKING:
    from waypoint.runtime import SessionRuntime

log = logging.getLogger(__name__)

# How long a send may take before it counts as sent without an answer.
SEND_TIMEOUT_SEC = 120.0
# How long ``stop`` lets running effects finish before cancelling them.
STOP_GRACE_SEC = 3.0


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, detail)


def _command_running(target_id: str) -> HTTPException:
    return _conflict(f"a compact or park command on {target_id} is still running")


class ContextWatchService:
    def __init__(self, runtime: "SessionRuntime") -> None:
        self._runtime = runtime
        self._store = runtime.storage.context_watches
        self._index = WriteIndex(runtime.storage)
        self._clock: Callable[[], float] = time.time
        self._call_later: Callable[..., asyncio.TimerHandle] | None = None
        self._send_timeout = SEND_TIMEOUT_SEC
        self._loop: asyncio.AbstractEventLoop | None = None
        self._consumer: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._stopping = False

    # ---- lifecycle --------------------------------------------------------------

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stopping = False
        with self._runtime.storage.exclusive():
            for record in self._store.load_all():
                self._index.register(Live(record))
            self._index.attach(self._loop)
        for live in self._index.live.values():
            self._recover(live)
        self._consumer = asyncio.create_task(self._run(), name="context-watch")
        for sid in self._index.live:
            self._index.enqueue(sid)

    async def stop(self) -> None:
        """Stop before anything else writes statuses on the way down."""
        self._stopping = True
        self._index.detach()
        for live in self._index.live.values():
            self._cancel_timer(live)
        running = [t for t in self._tasks if not t.done()]
        if running:
            await asyncio.wait(running, timeout=STOP_GRACE_SEC)
        consumer = self._consumer
        self._consumer = None
        await cancel_and_wait(*([consumer] if consumer else []), *self._tasks)
        self._tasks.clear()

    def _recover(self, live: Live) -> None:
        """Settle a pair a restart interrupted mid-send."""
        if live.record.state.pair is None or not live.record.state.pair.sending:
            return
        obs = self._observe(live)
        if obs is None:
            return
        plan = machine.recover(live.record, obs, self._clock())
        self._persist(live, plan)
        if plan.effects:
            self._start_effects(live, plan.effects)

    def forget(self, session_id: str) -> None:
        """A session was deleted: drop what the service holds for it."""
        live = self._index.live.get(session_id)
        if live is not None:
            self._unregister(live)
        self._index.mark_deleted(session_id)

    # ---- the consumer -----------------------------------------------------------------

    async def _run(self) -> None:
        while not self._stopping:
            for sid in await self._index.take():
                self._index.claim(sid)
                try:
                    self._evaluate(sid)
                except Exception:
                    log.exception("context watch evaluation failed", extra={"id": sid})

    def _evaluate(self, sid: str) -> None:
        live = self._index.live.get(sid)
        if (
            live is None
            or live.dead
            or live.effects_running
            or live.command_running
            or self._stopping
        ):
            return
        obs = self._observe(live)
        if obs is None:
            self._drop(live)
            return
        plan = machine.evaluate(live.record, obs, self._clock())
        self._persist(live, plan)
        if plan.effects:
            self._start_effects(live, plan.effects)
        self._arm(live, plan.wake_at)

    def _observe(self, live: Live) -> Observation | None:
        """What the machine reads, from one read of the target."""
        session = self._runtime.storage.get_session(live.sid)
        if session is None:
            return None
        return self._observation(live, session)

    def _observation(self, live: Live, session: SessionRecord) -> Observation:
        cfg = live.record.config
        compaction = resolve_compaction(self._runtime, session)
        timing = DEFAULT_TRANSPORT if compaction is None else compaction.transport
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
            lead_gone = session.status is SessionStatus.EXITED
        else:
            lead_gone = self._index.lead_gone(cfg.lead_id)
        return Observation(
            target=TargetObs(
                id=session.id,
                title=session.title,
                status=session.status,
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

    def _persist(self, live: Live, plan: Plan) -> None:
        if plan.changed:
            self._save(live)

    def _save(self, live: Live) -> None:
        """Write the watch, and publish the session when its summary changed."""
        if live.dead:
            return
        record = live.record
        record.updated_at = datetime.now(UTC)
        before = self._store.summaries.get(live.sid)
        self._store.save(record)
        if before != self._store.summaries.get(live.sid):
            self._runtime.publish_session_state_only(live.sid)

    def _arm(self, live: Live, wake_at: float | None) -> None:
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
    def _cancel_timer(live: Live) -> None:
        if live.timer is not None:
            live.timer.cancel()
        live.timer = None
        live.wake_at = None

    def _timer_fired(self, live: Live) -> None:
        live.timer = None
        live.wake_at = None
        if not live.dead and not self._stopping:
            self._index.enqueue(live.sid)

    def _unregister(self, live: Live) -> None:
        self._cancel_timer(live)
        self._index.unregister(live)

    def _drop(self, live: Live) -> None:
        """The watch ends: drop it and its row."""
        self._unregister(live)
        self._store.delete(live.sid)

    # ---- effects ------------------------------------------------------------------------

    def _spawn(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _start_effects(self, live: Live, effects: list[Effect]) -> None:
        live.effects_running = True
        self._spawn(self._run_effects(live, effects))

    async def _run_effects(self, live: Live, effects: list[Effect]) -> None:
        queue = deque(effects)
        try:
            while queue:
                if live.dead:
                    return
                effect = queue.popleft()
                try:
                    await self._run_effect(live, effect)
                except Exception as exc:
                    log.exception("context watch effect failed", extra={"id": live.sid})
                    if isinstance(effect, SendEffect):
                        queue.extend(self._abort_send(live, exc))
        finally:
            live.effects_running = False
            if not live.dead and not self._stopping:
                self._index.enqueue(live.sid)

    async def _run_effect(self, live: Live, effect: Effect) -> None:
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

    def _abort_send(self, live: Live, exc: Exception) -> list[Effect]:
        """A pair send that failed unexpectedly must not leave the pair marked as
        sending, which nothing would clear. Returns the effects that report it."""
        pair = live.record.state.pair
        if live.dead or pair is None or not pair.sending:
            return []
        obs = self._observe(live)
        if obs is None:
            self._drop(live)
            return []
        plan = machine.fail_sending(
            live.record,
            obs,
            self._clock(),
            f"the send failed unexpectedly ({type(exc).__name__})",
        )
        self._save(live)
        return plan.effects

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
        except Exception as exc:
            log.debug(
                "context watch send refused", extra={"to": to, "error": repr(exc)}
            )
            return None
        return "held" if isinstance(result, HeldMessageRecord) else "delivered"

    # ---- commands -----------------------------------------------------------------------

    def _need(self, target_id: str) -> Live:
        if self._stopping:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "the backend is shutting down"
            )
        live = self._index.live.get(target_id)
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
        return HTTPException(422, str(exc))

    @contextmanager
    def _running_command(self, live: Live) -> Iterator[None]:
        """Own the watch while a command sends: a second caller is refused."""
        live.command_running = True
        try:
            yield
        finally:
            live.command_running = False
            if not live.dead:
                self._index.enqueue(live.sid)

    def get_watch(self, target_id: str) -> WatchStatus:
        return self._status(self._need(target_id))

    def list_watches(self, lead_id: str | None = None) -> list[WatchStatus]:
        return [
            self._status(live)
            for live in self._index.live.values()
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
        if target_id in self._index.live:
            raise _conflict(f"a context watch for {target_id} already exists")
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
        live = Live(WatchRecord(target_id=target_id, config=config))
        self._store.save(live.record)
        self._index.register(live)
        self._runtime.publish_session_state_only(target_id)
        self._index.enqueue(target_id)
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
            texts.validate_names(prompts or {})
            texts.validate_prompts(merged)
            new = WatchConfig.model_validate(data)
        except ValueError as exc:
            raise self._invalid(exc) from exc
        if new.lead_id != cfg.lead_id:
            self._index.remove_lead(cfg.lead_id, target_id)
            live.record.config = new
            self._index.add_lead(new.lead_id, target_id)
            live.record.state.lead_gone = False
            machine.log_line(
                live.record, self._clock(), f"lead re-pointed to {new.lead_id}"
            )
        else:
            live.record.config = new
        self._save(live)
        self._index.enqueue(target_id)
        return self._status(live)

    async def set_phase(
        self,
        target_id: str,
        phase: ContextWatchPhase,
        grounding: ContextWatchGrounding | None = None,
    ) -> WatchStatus:
        live = self._need(target_id)
        if phase is ContextWatchPhase.USER_HELD:
            if live.command_running:
                raise _command_running(target_id)
            if live.record.state.pair is not None:
                raise _conflict(
                    f"a compaction of {target_id} is in flight; hold the watch "
                    "once it has ended"
                )
        machine.write_phase(live.record, phase, self._clock(), grounding)
        self._save(live)
        self._index.enqueue(target_id)
        return self._status(live)

    async def stop_watch(self, target_id: str) -> None:
        self._drop(self._need(target_id))
        self._runtime.publish_session_state_only(target_id)

    # ---- compaction ---------------------------------------------------------------------

    async def compact(
        self,
        target_id: str,
        grounding: ContextWatchGrounding,
        *,
        grounding_only: bool = False,
        own_turn: bool = False,
        force: bool = False,
    ) -> WatchActionResult:
        live = self._need(target_id)
        session = self._require_session(target_id, "target")
        if live.command_running:
            raise _command_running(target_id)
        compaction = resolve_compaction(self._runtime, session)
        if compaction is None:
            raise _conflict(
                f"session {target_id} cannot be compacted by a watch; "
                "send it the compact command and the grounding message yourself"
            )
        obs = self._observation(live, session)
        now = self._clock()
        overridden = self._gate(
            live,
            obs,
            machine.begin_refusal(live.record, obs, now, own_turn=own_turn),
            force,
        )
        # The caller's own turn is never at rest, whatever its status says.
        forced_status = None if own_turn else machine.forced_status(obs.target, force)
        began = machine.compaction_began(live.record, now, grounding_only)
        with self._running_command(live):
            if compaction.transport.queues_during_turn:
                return await self._compact_queued(
                    live,
                    obs,
                    compaction.command,
                    grounding,
                    grounding_only=grounding_only,
                    began=began,
                    # Read before the first send: it flips the target to running.
                    target_idle=(obs.target.at_rest or forced_status is not None)
                    and not own_turn,
                    force=force,
                    overridden=overridden,
                    forced_status=forced_status,
                )
            self._take_effect(live, overridden)
            machine.begin_deferred(
                live.record,
                compaction.command,
                grounding,
                now,
                grounding_only=grounding_only,
                began=began,
                forced_status=forced_status,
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

    async def _compact_queued(
        self,
        live: Live,
        obs: Observation,
        command: str,
        grounding: ContextWatchGrounding,
        *,
        grounding_only: bool,
        began: float,
        target_idle: bool,
        force: bool,
        overridden: str | None,
        forced_status: SessionStatus | None,
    ) -> WatchActionResult:
        """A transport that queues ``/compact`` behind a running turn: send it
        now, then the grounding when the target is idle, else once its turn ends."""
        sid, lead = live.sid, live.record.config.lead_id
        result = WatchActionResult(target_id=sid, message="")
        held = False
        if not grounding_only:
            sent = await self._send(sid, command, lead)
            if sent is None or (sent == "unknown" and not force):
                raise _conflict(
                    f"{command} not confirmed (send: {sent or 'refused'}); "
                    "grounding not scheduled"
                )
            if sent == "unknown":
                self._note_forced(live, f"an unconfirmed {command}")
            result.compact = sent
            held = sent == "held"
        if live.dead:
            return result
        self._take_effect(live, overridden)
        if held or target_idle:
            machine.stamp_queued_pair(live.record, grounding, self._clock(), began)
            self._save(live)
            text = machine.grounding_message(live.record, grounding, obs)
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
        machine.begin_after_compact(
            live.record,
            command,
            grounding,
            self._clock(),
            began,
            # A delivered ``/compact`` ends the status the lead inspected.
            forced_status=forced_status if held or grounding_only else None,
        )
        self._save(live)
        result.message = "the grounding follows once the turn has ended"
        return result

    def _gate(
        self, live: Live, obs: Observation, refusal: str | None, force: bool
    ) -> str | None:
        """Refuse a command that cannot go ahead, or one whose ``refusal`` was not
        forced; return the refusal a forced one overrides."""
        if (gone := machine.gone_refusal(live.record, obs)) is not None:
            raise _conflict(gone)
        if not force:
            if refusal is not None:
                raise _conflict(f"{refusal}; force overrides this after inspection")
            return None
        pair = live.record.state.pair
        if pair is not None and pair.sending and live.effects_running:
            raise _conflict(
                f"a message of the pair in flight to {live.sid} is being sent; "
                "retry once it has gone out"
            )
        return refusal

    def _take_effect(self, live: Live, overridden: str | None) -> None:
        """A command took effect: record what forcing it overrode, and end the
        pair in flight it replaces."""
        if overridden is not None:
            self._note_forced(live, overridden)
        machine.take_effect(live.record, self._clock())

    def _note_forced(self, live: Live, overridden: str) -> None:
        """Record what a forced command went past, on the watch and in the log."""
        log.warning("context watch on %s forced past: %s", live.sid, overridden)
        machine.log_line(live.record, self._clock(), f"forced past: {overridden}")

    async def park(
        self, target_id: str, level: ContextWatchParkLevel, *, force: bool = False
    ) -> WatchActionResult:
        live = self._need(target_id)
        session = self._require_session(target_id, "target")
        if live.command_running:
            raise _command_running(target_id)
        obs = self._observation(live, session)
        overridden = self._gate(
            live, obs, machine.park_refusal(live.record, obs), force
        )
        grounding = (
            ContextWatchGrounding.PARK
            if level is ContextWatchParkLevel.REDRIVE
            else ContextWatchGrounding.PROCEED
        )
        lead = live.record.config.lead_id
        with self._running_command(live):
            sent = await self._send(
                target_id, machine.park_message(live.record, obs, level.value), lead
            )
            if sent is None:
                raise _conflict(f"the park request to {target_id} was refused")
            if sent == "unknown" and not force:
                raise _conflict(
                    f"the park request to {target_id} is not confirmed "
                    "(send: unknown); read its events before sending again"
                )
            if sent == "unknown":
                self._note_forced(live, "an unconfirmed park request")
            if not live.dead:
                self._take_effect(live, overridden)
                machine.write_phase(
                    live.record, ContextWatchPhase.PARKING, self._clock(), grounding
                )
                self._save(live)
            return WatchActionResult(
                target_id=target_id,
                message=(
                    f"park request ({level.value}): {sent}; "
                    f"phase parking, grounding {grounding.value}"
                ),
                park=sent,
            )

    # ---- status ---------------------------------------------------------------------------

    def _status(self, live: Live) -> WatchStatus:
        session = self._runtime.storage.get_session(live.sid)
        compaction = None
        if (
            session is not None
            and (found := resolve_compaction(self._runtime, session)) is not None
        ):
            compaction = WatchCompaction(
                command=found.command,
                note=found.note,
                self_compact_allow_rule=found.allow_rule,
                noted_at=self._store.compaction_noted_at(
                    live.sid, found.note, live.record.effective_phase().noted_since
                ),
            )
        return build_status(live.record, session, compaction)


def _consume_exception(task: "asyncio.Future[Any]") -> None:
    """A send that outlives its timeout must not log 'never retrieved'."""
    if not task.cancelled():
        task.exception()
