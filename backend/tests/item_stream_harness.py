"""Shared setup for the streamed item tests."""

from datetime import UTC, datetime, timedelta
from typing import Any

from waypoint.schemas import (
    EventKind,
    EventRecord,
    SessionRecord,
    SessionSource,
    SessionStatus,
)
from waypoint.storage import Storage

NOW = datetime(2026, 1, 1, tzinfo=UTC)
AGENT_DELTA = "item/agentMessage/delta"


def codex_metadata(
    method: str, item_id: str | None = None, turn: str = "turn-1", **extra: Any
) -> dict[str, Any]:
    payload: dict[str, Any] = (
        {"turn": {"id": turn}}
        if method in ("turn/started", "turn/completed")
        else {"turnId": turn}
    )
    metadata: dict[str, Any] = {"method": method, "payload": payload, **extra}
    if item_id is not None:
        metadata["item_id"] = item_id
    return metadata


def seed_session(
    storage: Storage,
    session_id: str,
    status: SessionStatus = SessionStatus.IDLE,
    backend: str = "codex",
) -> None:
    storage.create_session(
        SessionRecord(
            id=session_id,
            backend=backend,
            source=SessionSource.MANAGED,
            title=session_id,
            cwd="/tmp",
            status=status,
            created_at=NOW,
            updated_at=NOW,
            last_event_at=NOW,
            raw_log_path="/tmp/raw.log",
            structured_log_path="/tmp/events.jsonl",
        )
    )


def append_event(
    storage: Storage,
    session_id: str,
    kind: EventKind,
    text: str,
    metadata: dict[str, Any],
) -> EventRecord:
    sequence = storage.next_sequence(session_id)
    return storage.append_event(
        EventRecord(
            session_id=session_id,
            ts=NOW + timedelta(seconds=sequence),
            kind=kind,
            text=text,
            metadata=metadata,
            sequence=sequence,
        )
    )
