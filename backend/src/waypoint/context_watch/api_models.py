"""Request and response models of the ``/api/.../context-watch`` surface."""

from datetime import datetime

from pydantic import BaseModel, Field

from waypoint.context_watch import texts
from waypoint.context_watch.contracts import PhaseRecord, WatchConfig, WatchRecord
from waypoint.schemas import (
    ContextWatchGrounding,
    ContextWatchLevel,
    ContextWatchParkLevel,
    ContextWatchPhase,
    SessionRecord,
    SessionStatus,
)


class WatchStartRequest(BaseModel):
    lead_id: str = Field(min_length=1)
    first: float | None = None
    second: float | None = None
    handoff: str | None = None
    prompts: dict[str, str] = Field(default_factory=dict)


class WatchUpdateRequest(BaseModel):
    """Only the fields present change. A ``null`` prompt clears its override;
    a ``null`` handoff clears the notes."""

    lead_id: str | None = Field(default=None, min_length=1)
    first: float | None = None
    second: float | None = None
    handoff: str | None = None
    prompts: dict[str, str | None] | None = None


class WatchPhaseRequest(BaseModel):
    phase: ContextWatchPhase
    grounding: ContextWatchGrounding | None = None


class WatchCompactRequest(BaseModel):
    grounding: ContextWatchGrounding
    grounding_only: bool = False
    # The caller is the target, inside its own turn.
    own_turn: bool = False


class WatchParkRequest(BaseModel):
    level: ContextWatchParkLevel


class WatchUsage(BaseModel):
    used_tokens: int
    context_window_tokens: int | None
    pct: float | None
    updated_at: datetime


class WatchCompaction(BaseModel):
    command: str
    note: str
    # When the newest compaction note since the current phase stamp appeared.
    noted_at: datetime | None = None


class WatchPrompt(BaseModel):
    name: str
    description: str
    placeholders: list[str]
    overridden: bool


class WatchStatus(BaseModel):
    target_id: str
    config: WatchConfig
    cycle_id: int
    level: ContextWatchLevel
    phase: PhaseRecord
    pair_running: bool
    lead_gone: bool
    # What the target is doing.
    status: SessionStatus | None = None
    # A ``waiting_input`` target whose turn ended on its own question.
    awaiting_answer: bool = False
    # The target's context usage now.
    usage: WatchUsage | None = None
    # ``None``: the session cannot be compacted by a watch.
    compaction: WatchCompaction | None = None
    prompts: list[WatchPrompt] = Field(default_factory=list)
    recent_log: list[str] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class WatchList(BaseModel):
    watches: list[WatchStatus]


class WatchActionResult(BaseModel):
    """What a compact or park command did, in the words the lead acts on."""

    target_id: str
    message: str
    # The delivery status of ``/compact``: delivered, held or unknown.
    compact: str | None = None
    # The delivery status of the grounding.
    grounding: str | None = None
    # The delivery status of the park request.
    park: str | None = None


def build_status(
    record: WatchRecord,
    session: SessionRecord | None,
    compaction: WatchCompaction | None,
) -> WatchStatus:
    """A watch as the API reports it, with what its target is doing now."""
    st = record.state
    usage = None
    if session is not None and (reading := session.context_usage) is not None:
        window = reading.context_window_tokens
        usage = WatchUsage(
            used_tokens=reading.used_tokens,
            context_window_tokens=window,
            pct=round(reading.used_tokens / window, 4) if window else None,
            updated_at=reading.updated_at,
        )
    return WatchStatus(
        target_id=record.target_id,
        config=record.config,
        cycle_id=st.cycle_id,
        level=st.cycle,
        phase=record.effective_phase(),
        pair_running=st.pair is not None,
        lead_gone=st.lead_gone,
        status=None if session is None else session.status,
        awaiting_answer=session is not None and session.awaiting_answer,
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
