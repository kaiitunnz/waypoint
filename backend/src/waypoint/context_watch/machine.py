"""The context watch state machine: pure functions of a watch, what was
observed of its sessions, and the time.

``evaluate`` decides what a watch should do now: an alert to its lead, the next
message of a compaction pair, and when to look again. It changes ``watch.state``
in place and reports whether anything worth persisting changed. It sends
nothing: the service runs the effects and reports their results back through
``alert_sent``, ``alert_failed`` and ``send_result``.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime

from waypoint.context_watch import texts
from waypoint.context_watch.contracts import (
    ALERT_RETRY_SEC,
    FORCED_REST,
    GONE,
    IDLE,
    LOG_LINES,
    PAIR_GIVE_UP_SEC,
    PAIR_POLL_SEC,
    PAIR_RECENT_SEC,
    PAIR_TURN_GIVE_UP_SEC,
    REFILL_SEC,
    REMINDER_SEC,
    STALL_SEC,
    STOPPED,
    CycleStamp,
    Pair,
    PhaseRecord,
    Step,
    WatchRecord,
)
from waypoint.schemas import ContextWatchGrounding as Grounding
from waypoint.schemas import ContextWatchLevel as Level
from waypoint.schemas import ContextWatchPhase as Phase
from waypoint.schemas import SessionStatus


@dataclass(frozen=True, slots=True)
class UsageObs:
    used_tokens: int
    window_tokens: int
    updated_at: float


@dataclass(frozen=True, slots=True)
class TargetObs:
    id: str
    title: str
    status: SessionStatus
    awaiting_answer: bool
    focus: bool
    last_event_at: float
    usage: UsageObs | None
    # Its session is being restored, so a message to it would be queued.
    restoring: bool = False

    @property
    def at_rest(self) -> bool:
        """The turn ended with nothing parking it: idle, or waiting only on its
        own question."""
        return self.status == SessionStatus.IDLE or (
            self.status == SessionStatus.WAITING_INPUT and self.awaiting_answer
        )

    @property
    def fraction(self) -> float | None:
        usage = self.usage
        if usage is None or not usage.used_tokens or not usage.window_tokens:
            return None
        return usage.used_tokens / usage.window_tokens


@dataclass(frozen=True, slots=True)
class Observation:
    """What the machine reads of a watch's sessions."""

    target: TargetObs
    # The lead exited or was deleted.
    lead_gone: bool
    # How long an idle target must have been quiet before ``/compact``.
    quiet_sec: float
    # How long after a compaction before its grounding.
    settle_sec: float


@dataclass(slots=True)
class AlertEffect:
    """A message to the lead."""

    level: str
    text: str
    # The cycle the watch moves to once a threshold alert has gone out.
    cycle: Level | None = None
    # The refill this alert reports, recorded once it has gone out.
    refill: CycleStamp | None = None
    # The stall this alert reports, recorded once it has gone out.
    stalled: CycleStamp | None = None
    # A threshold alert is recorded once sent and tried again otherwise; a pair
    # alert is told once.
    recorded: bool = True


@dataclass(slots=True)
class SendEffect:
    """The next message of a pair, to the target."""

    step: Step
    text: str


type Effect = AlertEffect | SendEffect


@dataclass(slots=True)
class Plan:
    effects: list[Effect] = field(default_factory=list)
    # Look again at this wall time (``None``: only a change wakes the watch).
    wake_at: float | None = None
    changed: bool = False

    def wake(self, at: float) -> None:
        if self.wake_at is None or at < self.wake_at:
            self.wake_at = at


def log_line(watch: WatchRecord, now: float, message: str) -> None:
    stamp = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d %H:%M:%SZ")
    watch.state.log = [*watch.state.log, f"{stamp} {message}"][-LOG_LINES:]


def write_phase(
    watch: WatchRecord,
    phase: Phase,
    now: float,
    grounding: Grounding | None = None,
    *,
    pending: bool = False,
    sent: bool = False,
    compaction_began_at: float | None = None,
) -> PhaseRecord:
    """Record a decision. An omitted grounding keeps the one recorded in this
    cycle. ``compaction_began_at`` marks the beginning of a compaction; a later
    compacting phase of the same cycle keeps it."""
    st = watch.state
    old = st.phase
    record = PhaseRecord(
        phase=phase,
        phase_at=now,
        cycle_id=st.cycle_id,
        grounding_pending=pending,
        sent_at=now if sent else None,
    )
    if grounding is not None:
        record.grounding = grounding
    elif old.cycle_id == st.cycle_id:
        record.grounding = old.grounding
    if compaction_began_at is not None:
        record.compaction_began_at = compaction_began_at
    elif phase is Phase.COMPACTING and old.cycle_id == st.cycle_id:
        record.compaction_began_at = old.compaction_began_at
    st.phase = record
    return record


def _stamp_compacting(watch: WatchRecord, now: float, *, sent: bool = False) -> None:
    """Move a parked pair (or one whose grounding is pending) to compacting. A
    later decision of the lead is left alone."""
    ph = watch.effective_phase()
    if ph.phase is Phase.PARKING or ph.grounding_pending:
        write_phase(watch, Phase.COMPACTING, now, ph.grounding, sent=sent)


# ---- alerts and cycles --------------------------------------------------------------


def _alert_text(
    watch: WatchRecord,
    target: TargetObs,
    usage: UsageObs,
    level: str,
    pct: float,
    refill_fast: bool,
) -> str:
    cfg = watch.config
    header = texts.alert_header(
        target.id, target.title, watch.state.cycle_id, level, refill_fast
    )
    body = texts.render(
        cfg,
        "alert",
        target=target.id,
        title=target.title,
        level=level,
        pct=texts.percent(pct),
        used_k=usage.used_tokens // 1000,
        window_k=usage.window_tokens // 1000,
        first=texts.percent(cfg.first),
        second=texts.percent(cfg.second),
        notes=texts.notes_phrase(cfg),
        notes_sentence=f" notes: {cfg.handoff}." if cfg.handoff else "",
    )
    text = f"{header} {body}"
    if level == "pair-stalled" and target.id == cfg.lead_id:
        text = _after_grounding(watch, target, text)
    return text


def _after_grounding(watch: WatchRecord, target: TargetObs, text: str) -> str:
    """A lead alerting itself has just been compacted, so it grounds first."""
    grounding = texts.grounding_text(
        watch.config, Grounding.PROCEED, target=target.id, title=target.title
    )
    return f"{grounding}, then handle this: {text}"


def _poll(
    watch: WatchRecord, obs: Observation, now: float, plan: Plan
) -> AlertEffect | None:
    """The threshold, reminder and stall rules."""
    cfg, st = watch.config, watch.state
    target = obs.target
    # Cleared even for an exited target: the lead's return is the only change
    # that evaluates its watch.
    if st.lead_gone and not obs.lead_gone:
        st.lead_gone = False
        plan.changed = True
    if target.status in GONE:
        return None
    if obs.lead_gone:
        if not st.lead_gone:
            st.lead_gone = True
            plan.changed = True
            log_line(
                watch,
                now,
                f"lead {cfg.lead_id} gone; holding alerts (set the lead to re-point)",
            )
        return None
    usage = target.usage
    pct = target.fraction
    if pct is None or usage is None:
        return None
    prev_pct, st.last_pct = st.last_pct, round(pct, 4)

    ph = watch.effective_phase()
    compacting = ph.phase is Phase.COMPACTING
    # Usage updates only at the target's next turn, so a reading from before the
    # pair would look like a refill, as would the last turn's before its grounding.
    fresh = not compacting or (
        not ph.grounding_pending and usage.updated_at > ph.phase_at
    )

    if pct < cfg.first and (st.cycle is not Level.ARMED or (compacting and fresh)):
        st.cycle = Level.ARMED
        st.cycle_id += 1
        st.refill_fast = False
        if prev_pct is None or pct < prev_pct:
            st.last_compaction_at = now
        plan.changed = True
        log_line(
            watch,
            now,
            f"usage {pct:.0%} below first threshold; re-armed cycle {st.cycle_id}",
        )
        return None

    if ph.phase is Phase.USER_HELD:
        return None

    stamp = CycleStamp(st.cycle_id, ph.phase_at)
    level: str | None = None
    cycle = st.cycle
    if fresh and pct >= cfg.second and cycle in (Level.ARMED, Level.FIRST):
        level, cycle = "second", Level.SECOND
    elif fresh and pct >= cfg.first and cycle is Level.ARMED:
        level, cycle = "first", Level.FIRST
    elif compacting and fresh and pct >= cfg.first and st.refill_key != stamp:
        level = "second" if pct >= cfg.second else "first"
    if level:
        refill_fast = compacting or (
            st.last_compaction_at is not None
            and now - st.last_compaction_at < REFILL_SEC
        )
        if st.refill_fast != refill_fast:
            plan.changed = True
        st.refill_fast = refill_fast
    elif (
        cycle is not Level.ARMED
        and ph.phase is Phase.NORMAL
        and now - st.last_alert_at >= REMINDER_SEC
    ):
        level = "reminder-second" if cycle is Level.SECOND else "reminder-first"
    elif (
        compacting
        and target.status in IDLE
        and now - ph.phase_at >= STALL_SEC
        and st.stalled_key != stamp
    ):
        level = "pair-stalled"

    if not level:
        # Time alone makes a reminder or a stall due.
        if cycle is not Level.ARMED and ph.phase is Phase.NORMAL:
            plan.wake(st.last_alert_at + REMINDER_SEC)
        if compacting and target.status in IDLE and st.stalled_key != stamp:
            plan.wake(ph.phase_at + STALL_SEC)
        return None
    if now < st.alert_retry_at:
        plan.wake(st.alert_retry_at)
        return None

    stalled = level == "pair-stalled"
    return AlertEffect(
        level=level,
        text=_alert_text(watch, target, usage, level, pct, st.refill_fast),
        cycle=cycle,
        refill=stamp if compacting and not stalled else None,
        stalled=stamp if stalled else None,
    )


def alert_sent(watch: WatchRecord, effect: AlertEffect, now: float, sent: str) -> None:
    """Record a threshold alert that went out."""
    st = watch.state
    log_line(
        watch,
        now,
        f"alert {effect.level} at {st.last_pct or 0:.0%} (send: {sent})",
    )
    if not effect.recorded:
        return
    if effect.cycle is not None:
        st.cycle = effect.cycle
    st.last_alert_at = now
    st.alert_retry_at = 0.0
    if effect.refill is not None:
        st.refill_key = effect.refill
    if effect.stalled is not None:
        st.stalled_key = effect.stalled


def alert_failed(watch: WatchRecord, effect: AlertEffect, now: float) -> None:
    """A threshold alert that could not be sent is tried again later; a pair
    alert is not."""
    retry = "retrying" if effect.recorded else "not retried"
    log_line(watch, now, f"alert {effect.level} failed to send; {retry}")
    if effect.recorded:
        watch.state.alert_retry_at = now + ALERT_RETRY_SEC


# ---- the compaction pair -----------------------------------------------------------


def _pair_alert(
    watch: WatchRecord,
    obs: Observation,
    now: float,
    level: str,
    reason: str,
    compact_sent: bool,
) -> AlertEffect | None:
    """Tell a live lead how a pair ended."""
    log_line(watch, now, f"{level}: {reason}")
    cfg = watch.config
    target = obs.target
    if obs.lead_gone:
        return None
    # A send would start a session working again that stopped for a person.
    if watch.target_id == cfg.lead_id and target.status in STOPPED:
        return None
    header = texts.alert_header(
        watch.target_id, target.title, watch.state.cycle_id, level, False
    )
    body = texts.render(
        cfg,
        "pair_alert",
        target=watch.target_id,
        title=target.title,
        level=level,
        reason=reason,
    )
    text = f"{header} {body}"
    if compact_sent and watch.target_id == cfg.lead_id:
        text = _after_grounding(watch, target, text)
    return AlertEffect(level=level, text=text, recorded=False)


def grounding_message(
    watch: WatchRecord, grounding: Grounding, obs: Observation
) -> str:
    return texts.grounding_text(
        watch.config, grounding, target=watch.target_id, title=obs.target.title
    )


def _abandon_pair(watch: WatchRecord, now: float) -> None:
    log_line(watch, now, "target gone; pair abandoned")
    watch.state.pair = None


def _stale_reason(watch: WatchRecord, pair: Pair) -> str | None:
    """Why the pair's next message no longer applies, or ``None``."""
    phase = watch.effective_phase().phase
    if pair.step == "compact":
        ok = phase is Phase.PARKING
    else:
        ok = not pair.grounding_only or phase in (Phase.PARKING, Phase.COMPACTING)
    return None if ok else f"the phase changed to {phase.value}"


def _progress_pair(
    watch: WatchRecord, obs: Observation, now: float, plan: Plan
) -> None:
    pair = watch.state.pair
    if pair is None or pair.sending:
        return
    target = obs.target
    if target.status in GONE:
        _abandon_pair(watch, now)
        plan.changed = True
        return
    if now >= pair.deadline_at:
        _finish_failed(watch, obs, now, plan, f"gave up with the target {pair.seen}")
        return
    pair.seen = target.status.value
    if target.restoring:
        plan.wake(min(now + PAIR_POLL_SEC, pair.deadline_at))
        return
    if pair.forced_status is not None and target.status != pair.forced_status:
        pair.forced_status = None
        plan.changed = True
    if target.status in STOPPED and target.status != pair.forced_status:
        _finish_failed(watch, obs, now, plan, f"the target is {target.status}")
        return
    send_in_focus = pair.after_compact and pair.step == "grounding"
    if target.focus and not send_in_focus:
        # Releasing Focus is a write the watch sees; only the give-up needs a timer.
        pair.seen = "in Focus"
        plan.wake(pair.deadline_at)
        return
    if not target.focus:
        if not (target.at_rest or target.status == pair.forced_status):
            # A status change wakes the watch; only the give-up needs a timer.
            plan.wake(pair.deadline_at)
            return
        quiet_for = (
            obs.settle_sec
            if pair.step == "grounding" and not pair.grounding_only
            else obs.quiet_sec
        )
        quiet_left = quiet_for - (now - target.last_event_at)
        if quiet_left > 0:
            plan.wake(min(now + quiet_left, pair.deadline_at))
            return
    if now < pair.retry_at:
        plan.wake(min(pair.retry_at, pair.deadline_at))
        return
    if (reason := _stale_reason(watch, pair)) is not None:
        _finish_failed(watch, obs, now, plan, reason)
        return
    if pair.step == "grounding":
        # A refused send comes back here with the phase already stamped.
        _stamp_compacting(watch, now, sent=True)
        text = grounding_message(watch, pair.grounding, obs)
    else:
        text = pair.command
    pair.sending = True
    plan.changed = True
    plan.effects.append(SendEffect(step=pair.step, text=text))
    plan.wake(pair.deadline_at)


def _finish_failed(
    watch: WatchRecord,
    obs: Observation,
    now: float,
    plan: Plan,
    reason: str,
    went_out: str | None = None,
) -> None:
    pair = watch.state.pair
    assert pair is not None
    plan.changed = True
    if pair.compact_sent:
        _stamp_compacting(watch, now)
    elif watch.effective_phase().phase is Phase.PARKING:
        write_phase(watch, Phase.NORMAL, now)
    if went_out is None:
        went_out = (
            f"{pair.command} went out" if pair.compact_sent else "nothing went out"
        )
    effect = _pair_alert(
        watch, obs, now, "pair-failed", f"{reason}; {went_out}", pair.compact_sent
    )
    watch.state.pair = None
    if effect is not None:
        plan.effects.append(effect)


def send_result(
    watch: WatchRecord,
    effect: SendEffect,
    status: str | None,
    obs: Observation,
    now: float,
) -> Plan:
    """Apply what sending a pair message came to: ``delivered``, ``held``, or
    ``None`` for a refusal."""
    plan = Plan(changed=True)
    pair = watch.state.pair
    if pair is None:
        return plan
    pair.sending = False
    if status is None:
        log_line(watch, now, f"{effect.text!r} refused; retrying")
        pair.deadline_at = min(pair.deadline_at, now + PAIR_GIVE_UP_SEC)
        pair.retry_at = now + PAIR_POLL_SEC
        return plan
    if status != "held":
        # The target took the message: the status the lead inspected is over.
        pair.forced_status = None
    if effect.step == "compact":
        log_line(watch, now, f"{effect.text} sent (send: {status})")
        pair.compact_sent = True
        if status == "held":
            _stamp_compacting(watch, now)
            watch.state.pair = None
            if (
                alert := _pair_alert(
                    watch,
                    obs,
                    now,
                    "pair-held",
                    f"{effect.text} is held in the target's queue",
                    True,
                )
            ) is not None:
                plan.effects.append(alert)
            return plan
        pair.step = "grounding"
        pair.deadline_at = now + PAIR_GIVE_UP_SEC
        pair.retry_at = 0.0
        pair.seen = "unreadable"
        return plan
    log_line(watch, now, f"grounding sent (send: {status})")
    watch.state.pair = None
    if status == "held":
        # The grounding is queued, so the lead needs no second one.
        if (
            alert := _pair_alert(
                watch,
                obs,
                now,
                "pair-held",
                "the grounding is held in the target's queue",
                False,
            )
        ) is not None:
            plan.effects.append(alert)
    return plan


def recover(watch: WatchRecord, obs: Observation, now: float) -> Plan:
    """Settle a pair a restart interrupted mid-send: whether the message went
    out is unknown, so it is reported, not sent again."""
    pair = watch.state.pair
    if pair is None or not pair.sending:
        return Plan()
    what = pair.command if pair.step == "compact" else "the grounding"
    return fail_sending(watch, obs, now, f"the backend restarted while sending {what}")


def fail_sending(watch: WatchRecord, obs: Observation, now: float, reason: str) -> Plan:
    """End a pair whose send did not come back cleanly. A ``/compact`` may have
    gone out, so the lead is told to read the events; nothing is sent again."""
    plan = Plan(changed=True)
    pair = watch.state.pair
    if pair is None:
        return plan
    pair.sending = False
    if pair.step == "compact":
        pair.compact_sent = True
        went_out = f"{pair.command} may or may not have gone out"
    elif pair.compact_sent:
        went_out = (
            f"{pair.command} went out; the grounding may or may not have gone out"
        )
    else:
        went_out = "the grounding may or may not have gone out"
    _finish_failed(watch, obs, now, plan, reason, went_out)
    return plan


# ---- starting a pair -----------------------------------------------------------------


def forced_status(target: TargetObs, force: bool) -> SessionStatus | None:
    """The status a forced command counts as at rest: the stopped or waiting
    status the lead inspected, or ``None``."""
    if force and not target.at_rest and target.status in FORCED_REST:
        return target.status
    return None


def gone_refusal(watch: WatchRecord, obs: Observation) -> str | None:
    """Why no command can reach the target, whatever ``force`` says."""
    if obs.target.status in GONE:
        return f"session {watch.target_id} is gone"
    return None


def begin_refusal(
    watch: WatchRecord,
    obs: Observation,
    now: float,
    *,
    own_turn: bool,
) -> str | None:
    """Why a compaction should not start now, or ``None``; ``force`` overrides it."""
    target = obs.target
    if watch.state.pair is not None:
        return f"a compaction of {watch.target_id} is already running"
    sent_at = watch.state.phase.sent_at or 0.0
    if (left := PAIR_RECENT_SEC - (now - sent_at)) > 0:
        return (
            f"a compaction pair went to {watch.target_id} just now; "
            f"wait {left:.0f}s and re-run only if it is still needed"
        )
    # A Bash dialog answered in the terminal leaves the caller at waiting_input
    # until the tool returns, and a real dialog comes back held.
    if target.status in STOPPED or (
        target.status == SessionStatus.WAITING_INPUT
        and not own_turn
        and not target.at_rest
    ):
        return needs_a_person(watch.target_id, target)
    return None


def needs_a_person(session_id: str, target: TargetObs) -> str:
    return f"session {session_id} is {target.status} and needs a person first"


def park_refusal(watch: WatchRecord, obs: Observation) -> str | None:
    """Why a park request should not go out now, or ``None``; ``force``
    overrides it."""
    target = obs.target
    if watch.state.pair is not None:
        return f"a compaction of {watch.target_id} is already running"
    if target.status in STOPPED:
        return needs_a_person(watch.target_id, target)
    return None


def take_effect(watch: WatchRecord, now: float) -> None:
    """A command has taken effect: end the pair in flight it replaces."""
    if watch.state.pair is not None:
        log_line(watch, now, "the pair in flight was replaced by a forced command")
        watch.state.pair = None


def park_message(watch: WatchRecord, obs: Observation, level: str) -> str:
    """The park request: the lead's text for ``level``, under the lead's header."""
    cfg = watch.config
    target = obs.target
    fraction = target.fraction
    body = texts.render(
        cfg,
        f"park_{level}",
        pct="a high level" if fraction is None else texts.percent(fraction),
        notes=texts.notes_phrase(cfg),
        lead=cfg.lead_id,
        target=watch.target_id,
        title=target.title,
    )
    return f"[wp-msg from={cfg.lead_id} reply-to={cfg.lead_id}] {body}"


def compaction_began(watch: WatchRecord, now: float, grounding_only: bool) -> float:
    """When the compaction a command starts began: now, or for a pair that sends
    only the grounding, when the compaction the lead found already done did."""
    return watch.effective_phase().noted_since if grounding_only else now


def begin_deferred(
    watch: WatchRecord,
    command: str,
    grounding: Grounding,
    now: float,
    began: float,
    *,
    grounding_only: bool,
    forced_status: SessionStatus | None = None,
) -> None:
    """A target that cannot queue ``/compact``: park, and let ``evaluate`` send
    the pair once the target is idle and quiet."""
    write_phase(
        watch,
        Phase.PARKING,
        now,
        grounding,
        compaction_began_at=began,
    )
    watch.state.pair = Pair(
        grounding=grounding,
        command=command,
        grounding_only=grounding_only,
        step="grounding" if grounding_only else "compact",
        deadline_at=now + PAIR_GIVE_UP_SEC,
        forced_status=forced_status,
    )


def stamp_queued_pair(
    watch: WatchRecord, grounding: Grounding, now: float, began: float
) -> None:
    """A queueing target's ``/compact`` is out and its grounding goes out next."""
    write_phase(
        watch,
        Phase.COMPACTING,
        now,
        grounding,
        sent=True,
        compaction_began_at=began,
    )


def begin_after_compact(
    watch: WatchRecord,
    command: str,
    grounding: Grounding,
    now: float,
    began: float,
    *,
    forced_status: SessionStatus | None = None,
) -> None:
    """A queueing target still running its turn: the grounding goes out once the
    turn ends. ``/compact`` is already out (or the target was compacted by hand),
    so a failure reports it as sent."""
    write_phase(
        watch,
        Phase.COMPACTING,
        now,
        grounding,
        pending=True,
        sent=True,
        compaction_began_at=began,
    )
    watch.state.pair = Pair(
        grounding=grounding,
        command=command,
        after_compact=True,
        step="grounding",
        compact_sent=True,
        deadline_at=now + PAIR_TURN_GIVE_UP_SEC,
        forced_status=forced_status,
    )


def queued_held_alert(
    watch: WatchRecord, obs: Observation, now: float
) -> AlertEffect | None:
    return _pair_alert(
        watch, obs, now, "pair-held", "the pair is held in the target's queue", False
    )


def _lapse_on_exit(watch: WatchRecord, now: float, plan: Plan) -> None:
    """An exited target keeps its watch, but whatever the lead decided about its
    running turn is over: a session resumed hours later starts from ``normal``."""
    if watch.state.phase.phase not in (Phase.NORMAL, Phase.USER_HELD):
        write_phase(watch, Phase.NORMAL, now)
        plan.changed = True


# ---- evaluation ------------------------------------------------------------------------


def evaluate(watch: WatchRecord, obs: Observation, now: float) -> Plan:
    """What the watch should do now."""
    plan = Plan()
    if obs.target.status in GONE:
        _lapse_on_exit(watch, now, plan)
    alert = _poll(watch, obs, now, plan)
    _progress_pair(watch, obs, now, plan)
    if alert is not None:
        # After the pair's send, which has just been judged ready and marked
        # sending: an alert waiting on the lead must not delay it.
        plan.effects.append(alert)
    return plan
