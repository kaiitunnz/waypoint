import itertools
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, NamedTuple

from waypoint.schemas import EventKind, EventRecord

# Set on an event that holds all of its item's events up to the sequence it names.
# Clients replace what they hold of the item with it.
WHOLE_ITEM_KEY = "whole_item_through"
# The kinds whose events a client coalesces by ``item_id``.
ITEM_EVENT_KINDS = (EventKind.AGENT_OUTPUT, EventKind.TOOL_RESULT)


class EventMark(NamedTuple):
    """What a walk over a stored transcript reads of one event."""

    # The event's place in its session.
    sequence: int
    # The event's kind.
    kind: EventKind
    # The event's metadata.
    metadata: dict[str, Any]


class ItemSpan(NamedTuple):
    """The sequences holding one item's events."""

    # The ``item_id`` the events share.
    item_id: str
    # The sequence of the item's first event.
    first_sequence: int
    # ``None`` reads to the session's last event.
    last_sequence: int | None = None
    # How many events the span is expected to hold, for sizing batches.
    rows: int = 0


@dataclass
class MergeStats:
    """What merging items replaced, counted over the items merged."""

    # Items merged.
    items: int = 0
    # Events the merged items held.
    rows_before: int = 0
    # Events they are stored as.
    rows_after: int = 0
    # Stored text and metadata of the events merged.
    bytes_before: int = 0
    # Stored text and metadata of the events that replace them.
    bytes_after: int = 0
    # The longest one batch took to commit, from taking the write lock; the
    # commit's checkpoint, which holds no writer up, is counted too.
    batch_seconds: float = 0.0

    def add(self, other: "MergeStats") -> None:
        self.items += other.items
        self.rows_before += other.rows_before
        self.rows_after += other.rows_after
        self.bytes_before += other.bytes_before
        self.bytes_after += other.bytes_after
        self.batch_seconds = max(self.batch_seconds, other.batch_seconds)


def metadata_item_id(metadata: Mapping[str, Any]) -> str | None:
    """The item an event with this metadata belongs to."""
    item_id = metadata.get("item_id")
    if isinstance(item_id, str) and item_id:
        return item_id
    return None


def read_item_id(event: dict[str, Any]) -> str | None:
    """Extract item_id from event metadata."""
    return metadata_item_id(event.get("metadata", {}))


def is_tool_result_delta(event: dict[str, Any]) -> bool:
    """Check if event is a tool result delta."""
    if event.get("kind") != "tool_result":
        return False
    meta = event.get("metadata", {})
    method = meta.get("method")
    return method in (
        "item/commandExecution/outputDelta",
        "item/fileChange/outputDelta",
    )


def is_todo_list_event(event: dict[str, Any]) -> bool:
    """Check if event is a todo list."""
    meta = event.get("metadata", {})
    if meta.get("item_type") == "todo_list":
        return True
    tool_name = meta.get("tool_name")
    if isinstance(tool_name, str):
        if tool_name.startswith("default_api:"):
            tool_name = tool_name[len("default_api:") :]
        if tool_name.lower() == "todowrite":
            return True
    return False


def merge_event_text(existing: dict[str, Any], incoming: dict[str, Any]) -> str:
    """Port of frontend mergeEventText."""
    if incoming.get("kind") == "agent_output":
        return existing.get("text", "") + incoming.get("text", "")

    if incoming.get("kind") != "tool_result":
        return incoming.get("text", "")

    if is_todo_list_event(existing) or is_todo_list_event(incoming):
        return incoming.get("text", "") or existing.get("text", "")

    if is_tool_result_delta(incoming):
        return existing.get("text", "") + incoming.get("text", "")

    if is_tool_result_delta(existing):
        return existing.get("text", "") or incoming.get("text", "")

    existing_text = existing.get("text", "")
    incoming_text = incoming.get("text", "")

    if not existing_text:
        return incoming_text

    if not incoming_text or existing_text == incoming_text:
        return existing_text

    separator = (
        "" if existing_text.endswith("\n") or incoming_text.startswith("\n") else "\n"
    )
    return existing_text + separator + incoming_text


def coalesce_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Walk events in ascending sequence order, one pass."""
    result: list[dict[str, Any]] = []
    lookup: dict[tuple[str, str], int] = {}
    seen_ids: set[int] = set()
    seen_sequences: set[int] = set()

    for event in events:
        event_id = event.get("id")
        seq = event.get("sequence")

        if event_id is not None:
            if event_id in seen_ids:
                continue
            seen_ids.add(event_id)

        if seq is not None:
            if seq in seen_sequences:
                continue
            seen_sequences.add(seq)

        kind = event.get("kind")
        item_id = read_item_id(event)

        if kind in ITEM_EVENT_KINDS and item_id:
            key = (kind, item_id)
            if key in lookup:
                idx = lookup[key]
                existing = result[idx]

                # Merge text
                existing["text"] = merge_event_text(existing, event)

                # Update ts, sequence, metadata
                existing["ts"] = event.get("ts", existing.get("ts"))
                existing["sequence"] = event.get("sequence", existing.get("sequence"))
                existing["metadata"] = {
                    **existing.get("metadata", {}),
                    **event.get("metadata", {}),
                }
            else:
                # new entry
                new_event = dict(event)
                idx = len(result)
                result.append(new_event)
                lookup[key] = idx
        else:
            # Everything else
            result.append(dict(event))

    return result


def _appends_to_its_item(event: dict[str, Any]) -> bool:
    """Whether merging ``event`` into its item only adds its text at the end."""
    if event.get("kind") == "agent_output":
        return True
    return is_tool_result_delta(event) and not is_todo_list_event(event)


def _join_appends(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``events`` of one item with each run that only appends made into one event.

    ``coalesce_events`` copies the text so far for every event it merges, which
    grows with the square of a long item's pieces; a run joins once.
    """
    joined: list[dict[str, Any]] = []
    for appends, run in itertools.groupby(events, key=_appends_to_its_item):
        if not appends:
            joined.extend(run)
            continue
        rows = list(run)
        metadata: dict[str, Any] = {}
        for row in rows:
            metadata.update(row["metadata"])
        joined.append(
            {
                **rows[-1],
                "text": "".join(row["text"] for row in rows),
                "metadata": metadata,
            }
        )
    return joined


def merge_item_rows(rows: list[EventRecord]) -> EventRecord:
    """One event standing for ``rows``, the events of one ``(kind, item_id)``.

    Its content is what a client that received every row shows. It takes the
    last row's id, so a catch-up returns it to a client missing any row, and the
    first row's sequence, so it keeps the item's place in the transcript and an
    older page returns it to a client holding only the item's end.
    """
    first, last = rows[0], rows[-1]
    merged = coalesce_events(_join_appends([row.model_dump() for row in rows]))[0]
    through = max(last.sequence, *(row.metadata.get(WHOLE_ITEM_KEY, 0) for row in rows))
    return last.model_copy(
        update={
            "text": merged["text"],
            "metadata": {**merged["metadata"], WHOLE_ITEM_KEY: through},
            "sequence": first.sequence,
        }
    )
