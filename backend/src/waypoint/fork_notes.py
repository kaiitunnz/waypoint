"""What a fork is called, and the notes that say where it came from."""

import re
from datetime import UTC, datetime

from waypoint.backends.base import ForkPlan
from waypoint.backends.events import mark_important
from waypoint.events import (
    FORK_COMPACTED_AT_KEY,
    FORK_ORIGIN_METHOD,
    FORK_SUMMARY_COMING_KEY,
    FORK_SUMMARY_METHOD,
)
from waypoint.schemas import (
    EventKind,
    EventRecord,
    SessionDeriveRequest,
    SessionRecord,
)


def fork_title(source: SessionRecord, overrides: SessionDeriveRequest) -> str:
    """The title asked for, else the source's with the next fork number."""
    if overrides.title is not None:
        return overrides.title
    title = source.title or source.id
    if match := re.match(r"^(.+) \(fork #(\d+)\)$", title):
        return f"{match.group(1)} (fork #{int(match.group(2)) + 1})"
    return f"{title} (fork #1)"


def forked_from(source: SessionRecord) -> str:
    return f"Forked from “{source.title or source.id}”"


def end_words(plan: ForkPlan) -> str | None:
    """Where a fork with an end stops, ``None`` for one that runs to now."""
    if not plan.ends_early:
        return None
    if plan.to_compaction:
        return "up to its last compaction"
    if plan.through_message:
        return f"up to “{plan.through_message}”"
    return "up to an earlier turn"


def origin_note(source: SessionRecord, plan: ForkPlan) -> str:
    """What the origin note of a fork of part of a conversation says."""
    name = forked_from(source)
    start: str | None = None
    match plan.kind:
        case "message":
            start = f"from “{plan.from_message or 'an earlier message'}”"
        case "compaction" if plan.to_compaction:
            return f"{name} · at its last compaction"
        case "compaction":
            start = "from its last compaction"
    return " · ".join(part for part in (name, start, end_words(plan)) if part)


def preamble(source: SessionRecord, plan: ForkPlan) -> list[EventRecord]:
    """The notes that head a fork which does not start at the beginning, not yet
    numbered."""
    if plan.kind == "through":
        return []
    metadata = mark_important({"method": FORK_ORIGIN_METHOD})
    if plan.kind == "summary":
        metadata[FORK_SUMMARY_COMING_KEY] = True
    if plan.compacted_at is not None:
        metadata[FORK_COMPACTED_AT_KEY] = plan.compacted_at.isoformat()
    notes = [(origin_note(source, plan), metadata)]
    if plan.summary:
        notes.append((plan.summary, mark_important({"method": FORK_SUMMARY_METHOD})))
    now = datetime.now(UTC)
    return [
        EventRecord(
            session_id=source.id,
            ts=now,
            kind=EventKind.SYSTEM_NOTE,
            text=text,
            metadata=note_metadata,
            sequence=0,
        )
        for text, note_metadata in notes
    ]
