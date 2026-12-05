"""Types and constants of the context watch (docs/context-watch.md).

A watch is one durable row per watched session: the config a caller sets, and
the state the machine in ``machine.py`` advances. Times in the state are wall
seconds (``time.time()``), so a restart resumes them.
"""

from datetime import UTC, datetime
from typing import Literal, NamedTuple, Self

from pydantic import BaseModel, Field, model_validator

from waypoint.schemas import (
    ContextWatchGrounding,
    ContextWatchLevel,
    ContextWatchPhase,
    ContextWatchSummary,
    SessionStatus,
)

DEFAULT_FIRST = 0.60
DEFAULT_SECOND = 0.70

# A level that holds with no phase recorded is alerted again this often.
REMINDER_SEC = 900
# A compacting phase with an idle target for this long is a stall.
STALL_SEC = 600
# A reading at the first threshold this soon after a compaction is a refill.
REFILL_SEC = 1800
# A pair that went out this recently refuses another.
PAIR_RECENT_SEC = 60
# A refused send is tried again this much later.
PAIR_POLL_SEC = 10
# A pair that cannot go out gives up after this long.
PAIR_GIVE_UP_SEC = 600
# A pair whose ``/compact`` is queued behind a turn gives up after this long.
PAIR_TURN_GIVE_UP_SEC = 6 * 3600
# A failed alert is tried again this much later.
ALERT_RETRY_SEC = 60
# How many lines the watch's log keeps.
LOG_LINES = 5

# The target stopped on an error or an interrupt and needs a person.
STOPPED = frozenset({SessionStatus.ERROR, SessionStatus.INTERRUPTED})
# States a forced command may count as at rest: the lead inspected the target.
FORCED_REST = STOPPED | {SessionStatus.WAITING_INPUT}
# A turn has ended: the target is idle or waiting only on its own question.
IDLE = frozenset({SessionStatus.IDLE, SessionStatus.WAITING_INPUT})
# The target's process is gone.
GONE = frozenset({SessionStatus.EXITED})

type Step = Literal["compact", "grounding"]


class CycleStamp(NamedTuple):
    """The phase an alert was sent for."""

    cycle_id: int
    phase_at: float


class WatchConfig(BaseModel):
    lead_id: str
    first: float = DEFAULT_FIRST
    second: float = DEFAULT_SECOND
    # Where the target keeps the notes it resumes from.
    handoff: str | None = None
    # Per-watch prompt overrides by name (``texts.PROMPTS``).
    prompts: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _thresholds_ordered(self) -> Self:
        if not 0 < self.first < self.second < 1:
            raise ValueError("thresholds must satisfy 0 < first < second < 1")
        return self


class PhaseRecord(BaseModel):
    """The lead's decision. It lapses with the cycle it was made in, except
    ``user-held``."""

    phase: ContextWatchPhase = ContextWatchPhase.NORMAL
    phase_at: float = 0.0
    cycle_id: int = 1
    grounding: ContextWatchGrounding | None = None
    # The grounding is not out yet, so the last turn's reading is not a refill.
    grounding_pending: bool = False
    # When the pair last went out; it outlives the lapse of the phase.
    sent_at: float | None = None
    # When the compaction this phase belongs to began, which a re-stamp of the
    # phase keeps: a compaction note after it is that compaction's.
    compaction_began_at: float | None = None

    @property
    def noted_since(self) -> float:
        """The time a compaction note must be newer than to belong to this phase."""
        began = self.compaction_began_at
        return self.phase_at if began is None else began


class Pair(BaseModel):
    """A compaction pair in flight: ``/compact``, then the grounding."""

    grounding: ContextWatchGrounding
    grounding_only: bool = False
    # The ``/compact`` is already queued behind the target's turn.
    after_compact: bool = False
    step: Step = "compact"
    # The message that starts the compaction.
    command: str
    compact_sent: bool = False
    deadline_at: float
    # Not before: a refused send waits this long.
    retry_at: float = 0.0
    # A send is out; a restart that finds it set cannot know whether it landed.
    sending: bool = False
    # What the target was last seen doing, for the failure reason.
    seen: str = "unreadable"
    # The status a forced command was run against: it counts as at rest until
    # the target is seen in any other status.
    forced_status: SessionStatus | None = None


class WatchState(BaseModel):
    cycle: ContextWatchLevel = ContextWatchLevel.ARMED
    cycle_id: int = 1
    phase: PhaseRecord = Field(default_factory=PhaseRecord)
    last_pct: float | None = None
    last_alert_at: float = 0.0
    # Not before: a threshold alert that could not be sent waits this long.
    alert_retry_at: float = 0.0
    last_compaction_at: float | None = None
    refill_fast: bool = False
    # The phase whose refill was already alerted.
    refill_key: CycleStamp | None = None
    # The phase whose stall was already alerted.
    stalled_key: CycleStamp | None = None
    lead_gone: bool = False
    pair: Pair | None = None
    log: list[str] = Field(default_factory=list)


class WatchRecord(BaseModel):
    target_id: str
    config: WatchConfig
    state: WatchState = Field(default_factory=WatchState)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    def effective_phase(self) -> PhaseRecord:
        """The phase in force: a stale one reads as ``normal``."""
        ph = self.state.phase
        if (
            ph.phase is ContextWatchPhase.USER_HELD
            or ph.cycle_id == self.state.cycle_id
        ):
            return ph
        return PhaseRecord(cycle_id=self.state.cycle_id)

    def summary(self) -> ContextWatchSummary:
        st = self.state
        return ContextWatchSummary(
            lead_id=self.config.lead_id,
            first=self.config.first,
            second=self.config.second,
            handoff=self.config.handoff,
            phase=self.effective_phase().phase,
            level=st.cycle,
            pair_running=st.pair is not None,
            lead_gone=st.lead_gone,
            overrides=sorted(self.config.prompts),
            alerted_at=(
                datetime.fromtimestamp(st.last_alert_at, UTC)
                if st.last_alert_at
                else None
            ),
        )
