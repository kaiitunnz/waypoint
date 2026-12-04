"""Request and response models of the ``/api/.../context-watch`` surface."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from waypoint.context_watch.contracts import PhaseRecord, WatchConfig
from waypoint.schemas import (
    ContextWatchGrounding,
    ContextWatchLevel,
    ContextWatchPhase,
    ContextWatchSummary,
)

type ParkLevel = Literal["first", "second", "redrive"]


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
    level: ParkLevel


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
    summary: ContextWatchSummary
    config: WatchConfig
    cycle_id: int
    level: ContextWatchLevel
    phase: PhaseRecord
    pair_running: bool
    lead_gone: bool
    # What the target is doing, and its context usage now. ``awaiting_answer``:
    # a ``waiting_input`` target whose turn ended on its own question.
    status: str | None = None
    awaiting_answer: bool = False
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
    # The delivery status of each message sent now: delivered, held or unknown.
    compact: str | None = None
    grounding: str | None = None
    park: str | None = None
