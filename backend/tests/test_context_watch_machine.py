"""The context watch state machine, driven by scripted observations.

``Sim`` plays the service's part: it observes a fake target and lead, calls
``evaluate``, runs the effects against scripted send results, and follows the
wake time the machine asks for. Nothing here sleeps or touches a database.
"""

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from waypoint.context_watch import machine, texts
from waypoint.context_watch.contracts import (
    PAIR_GIVE_UP_SEC,
    PAIR_POLL_SEC,
    PAIR_RECENT_SEC,
    PAIR_TURN_GIVE_UP_SEC,
    REFILL_SEC,
    REMINDER_SEC,
    STALL_SEC,
    WatchConfig,
    WatchRecord,
)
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
    ContextWatchLevel,
    ContextWatchPhase,
    SessionStatus,
)

T, L = "target-1", "lead-1"
PROCEED, PARK = ContextWatchGrounding.PROCEED, ContextWatchGrounding.PARK
NORMAL = ContextWatchPhase.NORMAL
PARKING = ContextWatchPhase.PARKING
COMPACTING = ContextWatchPhase.COMPACTING
USER_HELD = ContextWatchPhase.USER_HELD
DEFERRED = ContextWatchPhase.DEFERRED
ARMED, FIRST, SECOND = (
    ContextWatchLevel.ARMED,
    ContextWatchLevel.FIRST,
    ContextWatchLevel.SECOND,
)
G = "Ground yourself comprehensively and proceed"


class Sim:
    """A fake target and lead, a clock, and the service's effect loop."""

    def __init__(self, **cfg: Any) -> None:
        self.t = 1_000_000.0
        self.watch = WatchRecord(target_id=T, config=WatchConfig(lead_id=L, **cfg))
        self.status = SessionStatus.IDLE
        self.awaiting = False
        self.focus = False
        self.last_event_at = self.t - 1000
        self.usage_obs: UsageObs | None = None
        self.lead_gone = False
        self.quiet, self.settle = 2.0, 2.0
        self.sent: list[tuple[str, str]] = []
        self.results: list[str | None] = []
        self.on_send: Callable[[str, str], None] | None = None
        self.persisted = 0

    # ---- the world -------------------------------------------------------------

    def usage(self, pct: float, at: float | None = None) -> None:
        self.usage_obs = UsageObs(
            used_tokens=int(pct * 1000) * 1000,
            window_tokens=1_000_000,
            updated_at=self.t if at is None else at,
        )

    def obs(self) -> Observation:
        return Observation(
            target=TargetObs(
                id=T,
                title=T,
                status=self.status,
                awaiting_answer=self.awaiting,
                focus=self.focus,
                last_event_at=self.last_event_at,
                usage=self.usage_obs,
            ),
            lead_gone=self.lead_gone,
            quiet_sec=self.quiet,
            settle_sec=self.settle,
        )

    def send(self, sid: str, text: str) -> str | None:
        self.sent.append((sid, text))
        if self.on_send is not None:
            self.on_send(sid, text)
        return self.results.pop(0) if self.results else "delivered"

    # ---- the service ------------------------------------------------------------

    def run(self) -> Plan:
        """Evaluate and run effects until nothing more is due now."""
        for _ in range(20):
            plan = machine.evaluate(self.watch, self.obs(), self.t)
            self.persisted += plan.changed
            if not plan.effects:
                return plan
            for effect in plan.effects:
                self._dispatch(effect)
        raise AssertionError("the machine kept producing effects")

    def _dispatch(self, effect: Effect) -> None:
        if isinstance(effect, AlertEffect):
            status = self.send(L, effect.text)
            if status is None:
                machine.alert_failed(self.watch, effect, self.t)
            else:
                machine.alert_sent(self.watch, effect, self.t, status)
            return
        status = self.send(T, effect.text)
        follow = machine.send_result(self.watch, effect, status, self.obs(), self.t)
        for extra in follow.effects:
            self._dispatch(extra)

    def advance(self, seconds: float) -> Plan:
        self.t += seconds
        return self.run()

    def follow_wakes(self, limit: float = 120) -> None:
        """Let time pass to each wake the machine asked for, until none is due
        within ``limit`` seconds."""
        end = self.t + limit
        for _ in range(200):
            plan = self.run()
            if plan.wake_at is None or plan.wake_at > end:
                return
            self.t = max(self.t, plan.wake_at)
        raise AssertionError("the machine kept waking")

    # ---- reading ----------------------------------------------------------------

    def levels(self) -> list[str]:
        return [
            text.split("level=")[1].split("]")[0].split(" ")[0]
            for _, text in self.sent
            if "level=" in text
        ]

    @property
    def phase(self) -> ContextWatchPhase:
        return self.watch.effective_phase().phase

    @property
    def st(self) -> Any:
        return self.watch.state

    def park(self, grounding: ContextWatchGrounding = PROCEED) -> None:
        machine.write_phase(self.watch, PARKING, self.t, grounding)

    def idle_pair(self, **kw: Any) -> None:
        """A parked target that has been quiet for a long time, with an old
        reading below the thresholds."""
        self.usage(kw.pop("pct", 0.5), at=self.t - 1000)
        self.last_event_at = self.t - 1000
        machine.begin_deferred(
            self.watch,
            "/compact",
            kw.pop("grounding", PROCEED),
            self.t,
            self.t,
            **{"grounding_only": False, **kw},
        )


@pytest.fixture
def sim() -> Sim:
    return Sim()


def in_first(sim: Sim) -> None:
    """A watch that has sent its first alert."""
    sim.usage(0.65)
    sim.run()
    sim.sent.clear()


# ---- thresholds and cycles ------------------------------------------------------------


def test_first_then_second_alert_once_each(sim: Sim) -> None:
    sim.usage(0.65)
    sim.run()
    sim.advance(60)
    sim.usage(0.75)
    sim.advance(60)
    sim.advance(60)
    assert sim.levels() == ["first", "second"]
    assert all(sid == L for sid, _ in sim.sent)
    assert sim.st.cycle is SECOND


def test_a_jump_past_the_second_threshold_alerts_only_second(sim: Sim) -> None:
    sim.usage(0.9)
    sim.run()
    assert sim.levels() == ["second"]


def test_a_reminder_follows_after_the_reminder_interval(sim: Sim) -> None:
    sim.usage(0.65)
    plan = sim.run()
    assert plan.wake_at == sim.t + REMINDER_SEC
    sim.advance(REMINDER_SEC - 1)
    assert sim.levels() == ["first"]
    sim.advance(2)
    assert sim.levels() == ["first", "reminder-first"]


def test_a_reminder_at_the_second_level_says_so(sim: Sim) -> None:
    sim.usage(0.75)
    sim.run()
    sim.advance(REMINDER_SEC)
    assert sim.levels() == ["second", "reminder-second"]


def test_falling_below_first_rearms_and_lapses_the_phase(sim: Sim) -> None:
    in_first(sim)
    machine.write_phase(sim.watch, DEFERRED, sim.t)
    sim.usage(0.2)
    sim.run()
    assert (sim.st.cycle, sim.st.cycle_id) == (ARMED, 2)
    assert sim.phase is NORMAL


def test_user_held_outlives_a_rearm_and_silences_alerts(sim: Sim) -> None:
    in_first(sim)
    machine.write_phase(sim.watch, USER_HELD, sim.t)
    sim.usage(0.2)
    sim.run()
    assert sim.phase is USER_HELD
    sim.usage(0.9)
    sim.advance(REMINDER_SEC)
    assert sim.sent == []


def test_a_deferred_phase_silences_reminders_but_not_new_thresholds(sim: Sim) -> None:
    in_first(sim)
    machine.write_phase(sim.watch, DEFERRED, sim.t)
    sim.advance(REMINDER_SEC * 2)
    assert sim.sent == []
    sim.usage(0.75)
    sim.run()
    assert sim.levels() == ["second"]


def test_an_alert_that_fails_to_send_is_retried_and_not_recorded(sim: Sim) -> None:
    sim.usage(0.65)
    sim.results = [None]
    plan = sim.run()
    assert sim.st.cycle is ARMED
    assert plan.wake_at is not None and plan.wake_at > sim.t
    sim.follow_wakes(120)
    assert sim.st.cycle is FIRST
    assert sim.levels() == ["first", "first"]


def test_an_exited_target_sends_nothing_and_keeps_its_watch(sim: Sim) -> None:
    sim.usage(0.9)
    sim.status = SessionStatus.EXITED
    plan = sim.run()
    assert sim.sent == [] and plan.wake_at is None
    sim.status = SessionStatus.IDLE
    sim.run()
    assert sim.levels() == ["second"]


def test_a_gone_lead_holds_alerts_until_it_returns(sim: Sim) -> None:
    sim.usage(0.9)
    sim.lead_gone = True
    plan = sim.run()
    assert sim.sent == [] and sim.st.lead_gone and plan.changed
    assert "lead lead-1 gone" in sim.st.log[-1]
    sim.lead_gone = True
    plan = sim.run()
    assert not plan.changed, "the held state is logged once"
    sim.lead_gone = False
    sim.run()
    assert sim.levels() == ["second"] and not sim.st.lead_gone


def test_a_lead_back_while_the_target_is_exited_is_not_gone(sim: Sim) -> None:
    sim.usage(0.9)
    sim.lead_gone = True
    sim.run()
    sim.status = SessionStatus.EXITED
    sim.lead_gone = False
    plan = sim.run()
    assert not sim.st.lead_gone and plan.changed


def test_usage_without_a_window_is_ignored(sim: Sim) -> None:
    sim.usage_obs = UsageObs(used_tokens=900_000, window_tokens=0, updated_at=sim.t)
    sim.run()
    assert sim.sent == []


def test_an_idle_watch_asks_for_no_wake_and_no_write(sim: Sim) -> None:
    sim.usage(0.3)
    sim.run()
    persisted = sim.persisted
    sim.usage(0.31)
    plan = sim.run()
    assert plan.wake_at is None and not plan.changed
    assert sim.persisted == persisted


# ---- during and after a pair --------------------------------------------------------------


def test_a_fresh_high_reading_while_parking_is_no_refill_and_no_stall(sim: Sim) -> None:
    in_first(sim)
    sim.park()
    sim.t += STALL_SEC + 1
    sim.usage(0.66)
    sim.run()
    assert sim.sent == []


def test_a_low_reading_while_parking_in_an_armed_cycle_leaves_the_phase(
    sim: Sim,
) -> None:
    sim.park()
    sim.t += 5
    sim.usage(0.2)
    sim.run()
    assert (sim.st.cycle, sim.st.cycle_id) == (ARMED, 1)
    assert sim.phase is PARKING


def test_a_fresh_low_reading_after_the_stamp_rearms_an_armed_cycle(sim: Sim) -> None:
    machine.write_phase(sim.watch, COMPACTING, sim.t, PROCEED)
    sim.usage(0.2, at=sim.t - 1)
    sim.run()
    assert sim.st.cycle_id == 1
    sim.t += 5
    sim.usage(0.2)
    sim.run()
    assert sim.st.cycle_id == 2 and sim.phase is NORMAL


def test_a_reading_from_before_the_stamp_is_stale(sim: Sim) -> None:
    in_first(sim)
    sim.usage(0.66, at=sim.t - 1)
    machine.write_phase(sim.watch, COMPACTING, sim.t, PROCEED)
    sim.advance(60)
    assert sim.sent == []


def test_a_fresh_high_reading_after_the_stamp_is_a_refill(sim: Sim) -> None:
    in_first(sim)
    machine.write_phase(sim.watch, COMPACTING, sim.t, PROCEED)
    sim.advance(60)
    sim.usage(0.66)
    sim.run()
    assert sim.levels() == ["first"]
    assert "refill-fast" in sim.sent[0][1]
    sim.advance(60)
    assert sim.levels() == ["first"], "one refill alert per stamp"


def test_a_rise_soon_after_a_compaction_is_tagged_refill_fast(sim: Sim) -> None:
    in_first(sim)
    sim.usage(0.2)
    sim.run()
    sim.advance(REFILL_SEC - 10)
    sim.usage(0.65)
    sim.run()
    assert sim.levels() == ["first"]
    assert "refill-fast" in sim.sent[0][1]


def test_a_rise_long_after_a_compaction_is_not_refill_fast(sim: Sim) -> None:
    in_first(sim)
    sim.usage(0.2)
    sim.run()
    sim.advance(REFILL_SEC + 10)
    sim.usage(0.65)
    sim.run()
    assert "refill-fast" not in sim.sent[0][1]


def test_a_stalled_pair_alerts_once_per_stamp(sim: Sim) -> None:
    in_first(sim)
    sim.usage(0.66, at=sim.t - 1)
    machine.write_phase(sim.watch, COMPACTING, sim.t, PROCEED)
    plan = sim.run()
    assert plan.wake_at == sim.t + STALL_SEC
    sim.advance(STALL_SEC)
    sim.advance(60)
    assert sim.levels() == ["pair-stalled"]
    machine.write_phase(sim.watch, COMPACTING, sim.t, PROCEED)
    sim.advance(STALL_SEC)
    assert sim.levels() == ["pair-stalled", "pair-stalled"]


def test_a_stall_waits_for_the_target_to_be_idle(sim: Sim) -> None:
    in_first(sim)
    sim.usage(0.66, at=sim.t - 1)
    machine.write_phase(sim.watch, COMPACTING, sim.t, PROCEED)
    sim.status = SessionStatus.RUNNING
    sim.advance(STALL_SEC * 2)
    assert sim.sent == []
    sim.status = SessionStatus.IDLE
    sim.run()
    assert sim.levels() == ["pair-stalled"]


def test_a_stall_on_the_lead_itself_is_prefixed_with_the_grounding() -> None:
    sim = Sim()
    sim.watch.config.lead_id = T
    sim.lead_gone = False
    in_first(sim)
    sim.usage(0.65, at=sim.t - 1)
    machine.write_phase(sim.watch, COMPACTING, sim.t, PROCEED)
    sim.advance(STALL_SEC)
    assert sim.sent[0][1].startswith(
        "Ground yourself comprehensively and proceed, then"
    )


# ---- texts ---------------------------------------------------------------------------------


def test_grounding_text_names_the_notes_when_set() -> None:
    plain = WatchConfig(lead_id=L)
    noted = WatchConfig(lead_id=L, handoff="docs/notes.md")
    assert (
        texts.grounding_text(plain, PARK) == "Ground yourself comprehensively and park"
    )
    assert (
        texts.grounding_text(noted, PROCEED)
        == "Re-read docs/notes.md, then ground yourself comprehensively and proceed"
    )


def test_an_alert_names_the_skill_and_the_notes() -> None:
    sim = Sim(handoff="docs/notes.md")
    sim.usage(0.65)
    sim.run()
    text = sim.sent[0][1]
    assert text.startswith(f'[ctx-watch target={T} "{T}" cycle=1 level=first]')
    assert "context at 65% (650k of 1000k); thresholds 60%/70%." in text
    assert "notes: docs/notes.md." in text
    assert "waypoint-context skill's references/alerts.md" in text


def test_an_overridden_alert_body_keeps_the_header() -> None:
    sim = Sim(prompts={"alert": "{title} is at {pct}; see {notes}"})
    sim.usage(0.65)
    sim.run()
    assert sim.sent[0][1] == (
        f'[ctx-watch target={T} "{T}" cycle=1 level=first] '
        f"{T} is at 65%; see your notes"
    )


def test_an_override_with_an_unknown_placeholder_is_refused() -> None:
    with pytest.raises(texts.PromptError, match="unknown placeholder"):
        texts.validate_prompts({"alert": "{nope}"})
    for bad in ("{pct.real}", "{pct!r}", "{pct:>5}", "{pct[0]}", "{"):
        with pytest.raises(texts.PromptError):
            texts.validate_prompts({"alert": bad})
    with pytest.raises(texts.PromptError, match="unknown prompt"):
        texts.validate_prompts({"nope": "x"})
    with pytest.raises(texts.PromptError, match="longer"):
        texts.validate_prompts({"alert": "x" * 2001})
    texts.validate_prompts({"alert": "{{braces}} {pct}", "grounding": "go {action}"})


# ---- the compaction pair --------------------------------------------------------------------


def short_waits(sim: Sim) -> None:
    """``/compact`` starts a turn that ends a little later."""

    def on_send(sid: str, text: str) -> None:
        if sid == T and text == "/compact":
            sim.last_event_at = sim.t

    sim.on_send = on_send


def test_a_pair_sends_compact_then_stamps_then_grounds(sim: Sim) -> None:
    sim.idle_pair()
    phases: list[ContextWatchPhase] = []
    real = sim.on_send

    def spy(sid: str, text: str) -> None:
        phases.append(sim.phase)
        if real:
            real(sid, text)
        if text == "/compact":
            sim.last_event_at = sim.t

    sim.on_send = spy
    sim.follow_wakes()
    assert [text for _, text in sim.sent] == ["/compact", G]
    assert all(sid == T for sid, _ in sim.sent)
    assert phases == [PARKING, COMPACTING]
    assert sim.st.pair is None


def test_a_pair_waits_for_the_turn_and_the_quiet(sim: Sim) -> None:
    sim.idle_pair()
    short_waits(sim)
    sim.status = SessionStatus.RUNNING
    sim.last_event_at = sim.t
    start = sim.t
    sim.run()
    assert sim.sent == []
    sim.t += 30
    sim.status = SessionStatus.IDLE
    sim.last_event_at = sim.t
    plan = sim.run()
    assert sim.sent == [] and plan.wake_at == sim.t + sim.quiet
    sim.advance(sim.quiet)
    assert [text for _, text in sim.sent][0] == "/compact"
    assert sim.t - start >= 30 + sim.quiet


def test_the_grounding_waits_out_an_idle_flicker_during_the_compaction(
    sim: Sim,
) -> None:
    sim.idle_pair()
    short_waits(sim)
    sim.run()
    assert [text for _, text in sim.sent] == ["/compact"]
    sent_at = sim.t
    plan = sim.run()
    assert plan.wake_at == sent_at + sim.settle, "the grounding waits for the settle"
    sim.status = SessionStatus.RUNNING
    sim.run()
    sim.t += 10
    sim.status = SessionStatus.IDLE
    sim.last_event_at = sim.t
    sim.run()
    assert len(sim.sent) == 1
    sim.advance(sim.settle)
    assert [text for _, text in sim.sent] == ["/compact", G]


@pytest.mark.parametrize(
    ("quiet", "settle"), [(2, 2), (5, 5), (30, 5)], ids=["2s", "5s", "default"]
)
def test_each_transport_waits_its_own_quiet_and_settle(
    sim: Sim, quiet: float, settle: float
) -> None:
    sim.quiet, sim.settle = quiet, settle
    sim.idle_pair()
    sim.last_event_at = sim.t
    short_waits(sim)
    start = sim.t
    times: dict[str, float] = {}
    real_send = sim.send

    def timed(sid: str, text: str) -> str | None:
        times[text] = sim.t
        return real_send(sid, text)

    sim.send = timed  # type: ignore[method-assign]
    sim.follow_wakes()
    assert times["/compact"] - start == quiet
    assert times[G] - times["/compact"] == settle


@pytest.mark.parametrize(
    ("setup", "named"),
    [
        (lambda s: setattr(s, "status", SessionStatus.WAITING_INPUT), "waiting_input"),
        (lambda s: setattr(s, "focus", True), "in Focus"),
        (lambda s: setattr(s, "status", SessionStatus.RUNNING), "running"),
    ],
    ids=["dialog", "focus", "running"],
)
def test_a_target_that_never_gets_ready_fails_the_pair_with_nothing_sent(
    sim: Sim, setup: Callable[[Sim], None], named: str
) -> None:
    sim.idle_pair()
    setup(sim)
    start = sim.t
    sim.follow_wakes(PAIR_GIVE_UP_SEC + 10)
    assert [sid for sid, _ in sim.sent] == [L]
    assert sim.levels() == ["pair-failed"]
    assert named in sim.sent[0][1] and "nothing went out" in sim.sent[0][1]
    assert sim.phase is NORMAL and sim.st.pair is None
    assert sim.t - start == PAIR_GIVE_UP_SEC


@pytest.mark.parametrize("status", ["error", "interrupted"])
def test_a_stopped_target_fails_the_pair_at_once(sim: Sim, status: str) -> None:
    sim.idle_pair()
    sim.status = SessionStatus(status)
    start = sim.t
    sim.run()
    assert sim.t == start and sim.levels() == ["pair-failed"]
    assert f"the target is {status}" in sim.sent[0][1]


def test_a_failed_pair_lets_reminders_resume(sim: Sim) -> None:
    in_first(sim)
    sim.idle_pair(pct=0.65)
    sim.status = SessionStatus.RUNNING
    sim.follow_wakes(PAIR_GIVE_UP_SEC)
    assert sim.levels() == ["pair-failed"]
    sim.sent.clear()
    sim.advance(REMINDER_SEC)
    assert sim.levels() == ["reminder-first"]


def test_a_gone_target_abandons_the_pair_with_no_alert(sim: Sim) -> None:
    sim.idle_pair()
    sim.status = SessionStatus.EXITED
    sim.run()
    assert sim.sent == [] and sim.st.pair is None


def test_a_gone_lead_does_not_hold_up_the_pair(sim: Sim) -> None:
    sim.idle_pair()
    sim.lead_gone = True
    sim.follow_wakes()
    assert sim.sent[0][1] == "/compact"


def test_grounding_only_skips_compact_and_still_checks_the_phase(sim: Sim) -> None:
    sim.idle_pair(grounding_only=True)
    sim.run()
    assert [text for _, text in sim.sent] == [G]
    assert sim.phase is COMPACTING

    sim = Sim()
    sim.idle_pair(grounding_only=True)
    machine.write_phase(sim.watch, DEFERRED, sim.t)
    sim.run()
    assert [sid for sid, _ in sim.sent] == [L]
    assert "the phase changed to deferred; nothing went out" in sim.sent[0][1]
    assert sim.phase is DEFERRED


def test_a_compacting_phase_keeps_when_its_compaction_began_within_a_cycle(
    sim: Sim,
) -> None:
    machine.write_phase(sim.watch, PARKING, sim.t, PROCEED)
    machine.write_phase(sim.watch, COMPACTING, sim.t, compaction_began_at=sim.t - 30)
    machine.write_phase(sim.watch, COMPACTING, sim.t + 60)
    phase = sim.watch.effective_phase()
    assert (phase.phase_at, phase.noted_since) == (sim.t + 60, sim.t - 30)
    machine.write_phase(sim.watch, PARKING, sim.t + 80)
    phase = sim.watch.effective_phase()
    assert phase.compaction_began_at is None and phase.noted_since == sim.t + 80
    machine.write_phase(sim.watch, COMPACTING, sim.t + 85, compaction_began_at=sim.t)
    sim.watch.state.cycle_id += 1
    machine.write_phase(sim.watch, COMPACTING, sim.t + 90)
    assert sim.watch.state.phase.compaction_began_at is None


def test_a_phase_changed_before_compact_sends_nothing(sim: Sim) -> None:
    sim.idle_pair()
    machine.write_phase(sim.watch, DEFERRED, sim.t)
    sim.run()
    assert [sid for sid, _ in sim.sent] == [L]
    assert "the phase changed to deferred; nothing went out" in sim.sent[0][1]
    assert sim.phase is DEFERRED


def test_a_refused_send_retries_while_the_target_is_ready(sim: Sim) -> None:
    sim.idle_pair()
    sim.results = [None, "delivered", None, "delivered"]
    sim.follow_wakes()
    assert [text for _, text in sim.sent] == ["/compact", "/compact", G, G]


def test_a_refused_grounding_only_send_retries_after_its_stamp(sim: Sim) -> None:
    sim.idle_pair(grounding_only=True)
    sim.results = [None, "delivered"]
    sim.follow_wakes()
    assert [text for _, text in sim.sent] == [G, G]
    assert sim.phase is COMPACTING


def test_a_refused_send_is_not_repeated_while_the_target_is_busy(sim: Sim) -> None:
    sim.idle_pair()
    sim.results = [None]
    sim.on_send = lambda sid, text: setattr(sim, "status", SessionStatus.RUNNING)
    sim.run()
    assert len(sim.sent) == 1
    sim.follow_wakes(PAIR_POLL_SEC * 5)
    assert len(sim.sent) == 1


def test_a_refused_grounding_to_the_deadline_leaves_compacting(sim: Sim) -> None:
    sim.idle_pair()
    short_waits(sim)
    sim.results = ["delivered"] + [None] * 100
    sim.follow_wakes(PAIR_GIVE_UP_SEC + 100)
    assert "pair-failed" in sim.levels()
    failed = next(t for _, t in sim.sent if "level=pair-failed" in t)
    assert "/compact went out" in failed
    assert sim.phase is COMPACTING and sim.st.pair is None


def test_a_held_compact_counts_as_sent_and_a_stall_can_follow(sim: Sim) -> None:
    in_first(sim)
    sim.idle_pair(pct=0.65)
    sim.results = ["held"]
    sim.follow_wakes(60)
    assert sim.levels() == ["pair-held"]
    assert "/compact is held" in sim.sent[-1][1]
    assert sim.phase is COMPACTING and sim.st.pair is None
    sim.sent.clear()
    sim.usage(0.66, at=sim.t - 1)
    sim.advance(STALL_SEC)
    assert sim.levels() == ["pair-stalled"]


def test_a_held_grounding_alerts_with_no_second_grounding(sim: Sim) -> None:
    sim.idle_pair()
    short_waits(sim)
    sim.results = ["delivered", "held"]
    sim.follow_wakes()
    assert [text for _, text in sim.sent][:2] == ["/compact", G]
    assert sim.levels() == ["pair-held"]
    assert "the grounding is held" in sim.sent[-1][1]
    assert len([1 for _, text in sim.sent if text == G]) == 1


def test_a_rearm_after_compact_still_sends_the_grounding_without_a_stamp(
    sim: Sim,
) -> None:
    in_first(sim)
    sim.idle_pair(pct=0.65)
    short_waits(sim)
    sim.run()
    sim.usage(0.2)
    sim.run()
    assert sim.phase is NORMAL
    sim.follow_wakes()
    assert [text for _, text in sim.sent][:2] == ["/compact", G]
    assert sim.phase is NORMAL, "the lapse stands: no stamp resurrects the phase"


def test_the_self_prefix_comes_only_once_compact_has_gone_out() -> None:
    sim = Sim()
    sim.watch.config.lead_id = T
    sim.idle_pair()
    sim.status = SessionStatus.RUNNING
    sim.follow_wakes(PAIR_GIVE_UP_SEC)
    assert sim.sent[0][1].startswith("[ctx-watch"), "nothing went out: no prefix"

    sim = Sim()
    sim.watch.config.lead_id = T
    sim.idle_pair()
    short_waits(sim)

    sim.results = ["delivered"] + [None] * 100
    sim.follow_wakes(PAIR_GIVE_UP_SEC + 100)
    assert sim.sent[-1][1].startswith(f"{G}, then handle this: [ctx-watch")


def test_no_alert_goes_to_a_gone_lead(sim: Sim) -> None:
    sim.idle_pair()
    sim.lead_gone = True
    sim.status = SessionStatus.ERROR
    sim.run()
    assert sim.sent == []


def test_a_stopped_lead_that_is_the_target_gets_no_pair_alert() -> None:
    sim = Sim()
    sim.watch.config.lead_id = T
    sim.idle_pair()
    sim.status = SessionStatus.ERROR
    sim.run()
    assert sim.sent == []


# ---- starting a pair -------------------------------------------------------------------------


def refusal(sim: Sim, **kw: Any) -> str | None:
    return machine.begin_refusal(
        sim.watch,
        sim.obs(),
        sim.t,
        own_turn=kw.get("own_turn", False),
    )


def test_a_compaction_is_refused_while_the_target_is_gone_or_needs_a_person(
    sim: Sim,
) -> None:
    assert refusal(sim) is None
    sim.status = SessionStatus.EXITED
    assert "is gone" in (machine.gone_refusal(sim.watch, sim.obs()) or "")
    for status in ("error", "interrupted"):
        sim.status = SessionStatus(status)
        assert f"is {status} and needs a person first" in (refusal(sim) or "")
    sim.status = SessionStatus.WAITING_INPUT
    assert "needs a person first" in (refusal(sim) or "")
    assert refusal(sim, own_turn=True) is None, "a Bash dialog answered in the terminal"
    sim.awaiting = True
    assert refusal(sim) is None, "awaiting its own answer counts as idle"


def test_a_forced_pair_sends_compact_to_the_status_it_was_forced_past() -> None:
    for status in (
        SessionStatus.INTERRUPTED,
        SessionStatus.ERROR,
        SessionStatus.WAITING_INPUT,
    ):
        sim = Sim()
        sim.idle_pair(forced_status=status)
        sim.status = status
        sim.run()
        texts = [text for _, text in sim.sent]
        assert texts[0] == "/compact", status
        # Taking /compact ends the forced status, so a target that stays put
        # fails the pair rather than getting the grounding.
        if status in (SessionStatus.INTERRUPTED, SessionStatus.ERROR):
            assert "level=pair-failed" in texts[1] and sim.st.pair is None, status


def test_a_forced_pair_fails_on_a_stop_after_the_target_moved_on() -> None:
    sim = Sim()
    sim.idle_pair(forced_status=SessionStatus.INTERRUPTED)
    sim.status = SessionStatus.RUNNING
    sim.run()
    pair = sim.st.pair
    assert pair is not None and pair.forced_status is None
    sim.status = SessionStatus.INTERRUPTED
    sim.run()
    assert sim.st.pair is None
    assert [to for to, _ in sim.sent] == [L]
    assert "pair-failed" in sim.sent[0][1]


def test_only_a_stopped_or_waiting_target_not_at_rest_is_forced_past(sim: Sim) -> None:
    sim.status = SessionStatus.INTERRUPTED
    assert machine.forced_status(sim.obs().target, True) is SessionStatus.INTERRUPTED
    assert machine.forced_status(sim.obs().target, False) is None
    for status in (SessionStatus.RUNNING, SessionStatus.IDLE):
        sim.status = status
        assert machine.forced_status(sim.obs().target, True) is None, status
    sim.status = SessionStatus.WAITING_INPUT
    sim.awaiting = True
    assert machine.forced_status(sim.obs().target, True) is None


def test_take_effect_ends_the_pair_in_flight(sim: Sim) -> None:
    sim.idle_pair()
    machine.take_effect(sim.watch, sim.t)
    assert sim.st.pair is None
    assert "replaced by a forced command" in sim.st.log[-1]


def test_a_pair_in_flight_or_just_sent_refuses_another(sim: Sim) -> None:
    sim.idle_pair()
    assert "already running" in (refusal(sim) or "")
    sim.st.pair = None
    machine.write_phase(sim.watch, COMPACTING, sim.t, PROCEED, sent=True)
    assert "just now; wait 60s" in (refusal(sim) or "")
    sim.t += PAIR_RECENT_SEC - 10
    assert "wait 10s" in (refusal(sim) or "")
    sim.t += 10
    assert refusal(sim) is None


def test_the_window_outlives_the_rearm_a_finished_pair_brings(sim: Sim) -> None:
    in_first(sim)
    machine.write_phase(sim.watch, COMPACTING, sim.t, PROCEED, sent=True)
    sim.usage(0.2, at=sim.t + 1)
    sim.t += 2
    sim.run()
    assert sim.phase is NORMAL
    assert "just now" in (refusal(sim) or "")


def test_the_window_does_not_refuse_recovery_right_after_a_pair_failed(
    sim: Sim,
) -> None:
    sim.status = SessionStatus.RUNNING
    machine.begin_after_compact(sim.watch, "/compact", PROCEED, sim.t, sim.t)
    assert "already running" in (refusal(sim) or "")
    sim.status = SessionStatus.ERROR
    sim.run()
    assert sim.levels() == ["pair-failed"]
    assert sim.st.phase.sent_at is None, "the failure's stamp drops the window"
    sim.status = SessionStatus.IDLE
    assert refusal(sim) is None


def test_a_pair_the_machine_finished_refuses_another_until_the_window_passes(
    sim: Sim,
) -> None:
    sim.idle_pair()
    short_waits(sim)
    sim.follow_wakes()
    assert [text for _, text in sim.sent] == ["/compact", G]
    assert "just now" in (refusal(sim) or "")
    sim.t += PAIR_RECENT_SEC
    assert refusal(sim) is None


def test_the_window_is_dropped_by_the_next_write_that_is_not_a_send(sim: Sim) -> None:
    machine.write_phase(sim.watch, COMPACTING, sim.t, PROCEED, sent=True)
    assert sim.st.phase.sent_at == sim.t
    machine.write_phase(sim.watch, DEFERRED, sim.t + 1)
    assert sim.st.phase.sent_at is None


# ---- an exited or restoring target ---------------------------------------------------------


@pytest.mark.parametrize("phase", [PARKING, COMPACTING, DEFERRED])
def test_an_exit_lapses_the_phase_so_a_resume_starts_clean(
    sim: Sim, phase: ContextWatchPhase
) -> None:
    sim.usage(0.66, at=sim.t - 1)
    machine.write_phase(sim.watch, phase, sim.t, PROCEED, pending=True)
    sim.status = SessionStatus.EXITED
    plan = sim.run()
    assert plan.changed and sim.st.phase.phase is NORMAL
    assert not sim.st.phase.grounding_pending
    sim.status = SessionStatus.IDLE
    sim.advance(STALL_SEC * 3)
    assert "pair-stalled" not in sim.levels()


def test_an_exit_leaves_a_user_hold_alone(sim: Sim) -> None:
    machine.write_phase(sim.watch, USER_HELD, sim.t)
    sim.status = SessionStatus.EXITED
    sim.run()
    assert sim.phase is USER_HELD


def test_a_restoring_target_is_not_sent_to_and_is_rechecked(sim: Sim) -> None:
    sim.idle_pair()
    obs = sim.obs()
    assert obs.target is not None
    restoring = replace(obs, target=replace(obs.target, restoring=True))
    plan = machine.evaluate(sim.watch, restoring, sim.t)
    assert plan.effects == [] and plan.wake_at == sim.t + PAIR_POLL_SEC


# ---- a grounding that has to wait for the turn's end --------------------------------------------


def pending(sim: Sim, cycle: ContextWatchLevel = FIRST, pct: float = 0.75) -> None:
    sim.st.cycle = cycle
    machine.begin_after_compact(sim.watch, "/compact", PROCEED, sim.t, sim.t)
    sim.t += 5
    sim.usage(pct)


@pytest.mark.parametrize("cycle", [ARMED, FIRST])
def test_the_last_turns_reading_is_stale_until_the_grounding_goes_out(
    sim: Sim, cycle: ContextWatchLevel
) -> None:
    sim.status = SessionStatus.RUNNING
    pending(sim, cycle)
    sim.run()
    assert sim.sent == [] and sim.phase is COMPACTING


def test_a_low_reading_in_an_armed_cycle_waits_for_the_grounding_to_re_arm(
    sim: Sim,
) -> None:
    sim.status = SessionStatus.RUNNING
    pending(sim, ARMED, 0.2)
    sim.run()
    assert sim.st.cycle_id == 1
    machine.write_phase(sim.watch, COMPACTING, sim.t, PROCEED)
    sim.t += 5
    sim.usage(0.2)
    sim.run()
    assert sim.st.cycle_id == 2


def test_after_the_grounding_a_high_reading_is_a_real_refill(sim: Sim) -> None:
    sim.status = SessionStatus.RUNNING
    pending(sim)
    machine.write_phase(sim.watch, COMPACTING, sim.t, PROCEED)
    sim.t += 5
    sim.usage(0.75)
    sim.run()
    assert "refill-fast" in sim.sent[0][1]


def test_a_stall_still_fires_while_the_grounding_is_pending(sim: Sim) -> None:
    sim.status = SessionStatus.RUNNING
    pending(sim)
    sim.status = SessionStatus.IDLE
    sim.usage(0.75, at=sim.t - 1)
    sim.t += STALL_SEC
    plan = machine.evaluate(sim.watch, sim.obs(), sim.t)
    assert [e.level for e in plan.effects if isinstance(e, AlertEffect)] == [
        "pair-stalled"
    ]


def test_after_compact_sends_only_the_grounding_once_the_turn_ends(sim: Sim) -> None:
    sim.status = SessionStatus.RUNNING
    machine.begin_after_compact(sim.watch, "/compact", PROCEED, sim.t, sim.t)
    sim.results = [None, "delivered"]
    sim.run()
    assert sim.sent == []
    sim.status = SessionStatus.IDLE
    sim.last_event_at = sim.t
    sim.follow_wakes()
    assert sim.sent == [(T, G), (T, G)]
    ph = sim.st.phase
    assert ph.phase is COMPACTING and not ph.grounding_pending and ph.sent_at


def test_the_stamp_is_written_once_not_on_every_attempt(sim: Sim) -> None:
    machine.begin_after_compact(sim.watch, "/compact", PROCEED, sim.t, sim.t)
    sim.results = [None, None, "delivered"]
    sim.follow_wakes()
    assert [t for _, t in sim.sent] == [G, G, G]
    assert sim.st.phase.phase_at == sim.watch.state.phase.phase_at


def test_after_compact_sends_during_focus_and_alerts() -> None:
    sim = Sim()
    sim.watch.config.lead_id = T
    sim.focus = True
    machine.begin_after_compact(sim.watch, "/compact", PROCEED, sim.t, sim.t)
    sim.results = ["held"]
    sim.follow_wakes()
    assert sim.sent[0] == (T, G)
    assert sim.levels() == ["pair-held"]
    assert len(sim.sent) == 2, "no second grounding"


def test_after_compact_outlasts_a_long_turn(sim: Sim) -> None:
    sim.status = SessionStatus.RUNNING
    machine.begin_after_compact(sim.watch, "/compact", PROCEED, sim.t, sim.t)
    sim.follow_wakes(2 * PAIR_GIVE_UP_SEC)
    assert sim.sent == []
    sim.status = SessionStatus.IDLE
    sim.last_event_at = sim.t - 100
    sim.run()
    assert sim.sent == [(T, G)]


def test_after_compact_gives_up_after_its_cap_and_clears_the_flag(sim: Sim) -> None:
    sim.status = SessionStatus.RUNNING
    machine.begin_after_compact(sim.watch, "/compact", PROCEED, sim.t, sim.t)
    start = sim.t
    sim.follow_wakes(PAIR_TURN_GIVE_UP_SEC + 10)
    assert sim.t - start >= PAIR_TURN_GIVE_UP_SEC
    assert sim.levels() == ["pair-failed"]
    assert "/compact went out" in sim.sent[0][1]
    assert not sim.st.phase.grounding_pending


def test_after_compact_uses_the_short_cap_once_the_target_is_ready(sim: Sim) -> None:
    machine.begin_after_compact(sim.watch, "/compact", PROCEED, sim.t, sim.t)
    sim.last_event_at = sim.t - 100
    real = sim.send

    def refusing(sid: str, text: str) -> str | None:
        real(sid, text)
        return "delivered" if sid == L else None

    sim.send = refusing  # type: ignore[method-assign]
    start = sim.t
    sim.follow_wakes(PAIR_TURN_GIVE_UP_SEC)
    assert sim.t - start <= PAIR_GIVE_UP_SEC + 2 * PAIR_POLL_SEC
    assert sim.levels() == ["pair-failed"]


@pytest.mark.parametrize("later", ["user-held", "lapsed"])
def test_the_stamp_leaves_a_later_decision_alone(sim: Sim, later: str) -> None:
    sim.status = SessionStatus.RUNNING
    pending(sim)
    if later == "user-held":
        machine.write_phase(sim.watch, USER_HELD, sim.t)
    else:
        sim.st.cycle_id += 1
    sim.status = SessionStatus.IDLE
    sim.last_event_at = sim.t - 100
    sim.usage(0.5)
    sim.sent.clear()
    sim.run()
    assert sim.sent == [(T, G)]
    assert sim.phase is (USER_HELD if later == "user-held" else NORMAL)


def test_a_gone_target_clears_the_flag(sim: Sim) -> None:
    pending(sim)
    sim.status = SessionStatus.EXITED
    sim.run()
    assert sim.sent == [] and not sim.st.phase.grounding_pending
    assert sim.st.pair is None


# ---- a restart in the middle of a send ----------------------------------------------------------


def test_a_pair_interrupted_mid_compact_is_reported_not_resent(sim: Sim) -> None:
    sim.idle_pair()
    sim.on_send = None
    plan = machine.evaluate(sim.watch, sim.obs(), sim.t)
    assert isinstance(plan.effects[0], SendEffect) and sim.st.pair.sending
    # The process dies here; the next one recovers from the persisted state.
    plan = machine.recover(sim.watch, sim.obs(), sim.t)
    alerts = [e for e in plan.effects if isinstance(e, AlertEffect)]
    assert [a.level for a in alerts] == ["pair-failed"]
    assert "restarted while sending /compact" in alerts[0].text
    assert "may or may not have gone out" in alerts[0].text
    assert sim.st.pair is None and sim.phase is COMPACTING


def test_a_pair_interrupted_mid_grounding_is_reported(sim: Sim) -> None:
    sim.idle_pair(grounding_only=True)
    machine.evaluate(sim.watch, sim.obs(), sim.t)
    plan = machine.recover(sim.watch, sim.obs(), sim.t)
    assert isinstance(plan.effects[0], AlertEffect)
    text = plan.effects[0].text
    assert "restarted while sending the grounding" in text
    assert "the grounding may or may not have gone out" in text


def test_a_pair_interrupted_after_its_compact_reports_both_messages(sim: Sim) -> None:
    sim.idle_pair()
    pair = sim.st.pair
    pair.command, pair.compact_sent = "/condense", True
    pair.step, pair.sending = "grounding", True
    plan = machine.recover(sim.watch, sim.obs(), sim.t)
    text = plan.effects[0].text
    assert "restarted while sending the grounding" in text
    assert "/condense went out; the grounding may or may not have gone out" in text


def test_a_restart_mid_compact_names_the_agents_command(sim: Sim) -> None:
    sim.idle_pair()
    pair = sim.st.pair
    pair.command, pair.sending = "/condense", True
    plan = machine.recover(sim.watch, sim.obs(), sim.t)
    assert "restarted while sending /condense" in plan.effects[0].text


def test_a_pair_alert_that_cannot_be_sent_is_logged_as_not_retried(sim: Sim) -> None:
    sim.idle_pair()
    effect = AlertEffect(level="pair-failed", text="x", recorded=False)
    machine.alert_failed(sim.watch, effect, sim.t)
    assert sim.st.log[-1].endswith("failed to send; not retried")
    assert sim.st.alert_retry_at == 0.0


def test_a_held_compact_names_the_agents_command(sim: Sim) -> None:
    sim.idle_pair()
    sim.st.pair.command = "/condense"
    sim.results = ["held"]
    sim.follow_wakes()
    assert sim.sent[0][1] == "/condense"
    assert "/condense is held" in sim.sent[1][1]


def test_a_park_request_without_a_usage_reading_does_not_name_a_percentage(
    sim: Sim,
) -> None:
    assert "Your context is at a high level." in machine.park_message(
        sim.watch, sim.obs(), "first"
    )


def test_a_command_an_agent_declares_is_the_one_a_deferred_pair_sends(
    sim: Sim,
) -> None:
    sim.usage(0.5, at=sim.t - 1000)
    machine.begin_deferred(
        sim.watch, "/condense", PROCEED, sim.t, sim.t, grounding_only=False
    )
    sim.follow_wakes()
    assert sim.sent[0][1] == "/condense"


def test_a_target_waiting_on_its_own_question_is_ready_for_the_pair(sim: Sim) -> None:
    sim.idle_pair()
    sim.status = SessionStatus.WAITING_INPUT
    sim.awaiting = True
    sim.follow_wakes()
    assert [text for _, text in sim.sent] == ["/compact", G]


def test_a_compact_with_no_answer_counts_as_sent_and_is_not_sent_again(
    sim: Sim,
) -> None:
    sim.idle_pair()
    sim.results = ["unknown"]
    sim.follow_wakes(PAIR_GIVE_UP_SEC)
    assert [text for _, text in sim.sent].count("/compact") == 1
    assert sim.st.pair is None or sim.st.pair.compact_sent


def test_an_in_flight_pair_resumes_from_its_persisted_step(sim: Sim) -> None:
    sim.idle_pair()
    state = sim.watch.state.model_copy(deep=True)
    resumed = Sim()
    resumed.watch.state = state
    resumed.usage_obs = sim.usage_obs
    resumed.last_event_at = sim.last_event_at
    resumed.follow_wakes()
    assert [text for _, text in resumed.sent][0] == "/compact"


def test_recover_ignores_a_watch_with_nothing_in_flight(sim: Sim) -> None:
    assert not machine.recover(sim.watch, sim.obs(), sim.t).changed


# ---- summaries ----------------------------------------------------------------------------------


def test_the_summary_reports_what_the_ui_shows(sim: Sim) -> None:
    summary = sim.watch.summary()
    assert (summary.phase, summary.level) == (NORMAL, ARMED)
    in_first(sim)
    sim.park()
    summary = sim.watch.summary()
    assert (summary.phase, summary.level, summary.pair_running) == (
        PARKING,
        FIRST,
        False,
    )
    machine.begin_deferred(
        sim.watch, "/compact", PROCEED, sim.t, sim.t, grounding_only=False
    )
    assert sim.watch.summary().pair_running
    sim.lead_gone = True
    sim.run()
    assert sim.watch.summary().lead_gone
