"""Merging a streamed item's events into one once the item has finished.

An agent whose items arrive as many events implements ``StreamedItems``; its
``stream_mark`` says, for a live or a stored event, which events are pieces of an
item and which show that an item can receive no more. ``ItemStreams`` merges
items as the running backend sees them finish; ``finished_item_spans`` finds the
finished items of a stored session.
"""

import logging
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any

from waypoint.backends.base import StreamedItems
from waypoint.events import WHOLE_ITEM_KEY, ItemSpan, MergeStats
from waypoint.schemas import EventKind, EventRecord, SessionRecord, SessionStatus

if TYPE_CHECKING:
    from waypoint.backends.registry import BackendRegistry
    from waypoint.storage import Storage

log = logging.getLogger(__name__)

# The key a server's ``/health`` carries when it merges finished items.
MERGES_ITEMS_HEALTH_KEY = "merges_streamed_items"

# The kinds whose events a client coalesces by ``item_id``.
ITEM_EVENT_KINDS = (EventKind.AGENT_OUTPUT, EventKind.TOOL_RESULT)

# The events one maintenance transaction replaces at most, unless one item holds
# more: the write lock is held for a batch, and the server waits for it.
MERGE_BATCH_ROWS = 1000
# How long the maintenance run leaves the database alone between batches.
MERGE_BATCH_PAUSE_SECONDS = 0.05
_WALK_PAGE_ROWS = 5000


@dataclass(frozen=True)
class StreamMark:
    """What one event says about the streaming of its items."""

    # The event holds a piece of its item's text.
    piece: bool = False
    # Nothing more streams into the event's item.
    finishes_item: bool = False
    # The turn the event belongs to.
    turn: str | None = None
    # Nothing more streams into any item of ``turn``.
    ends_turn: bool = False
    # Every earlier turn is over.
    starts_turn: bool = False


def _item_id(metadata: Mapping[str, Any]) -> str | None:
    value = metadata.get("item_id")
    return value if isinstance(value, str) and value else None


def is_piece(plugin: StreamedItems, event: EventRecord) -> bool:
    mark = plugin.stream_mark(event.metadata)
    return mark is not None and mark.piece


@dataclass
class _OpenItem:
    first_sequence: int
    turn: str | None


class ItemStreams:
    """Merges the items of running sessions as they finish.

    It remembers where each item of a live session starts, so a merge reads only
    that item's stretch of the transcript. The memory lasts as long as the
    backend: a restart ends the agent processes, and with them their items, which
    ``waypoint maintenance merge-streamed-events`` then covers.
    """

    def __init__(self, storage: "Storage", registry: "BackendRegistry") -> None:
        self._storage = storage
        self._registry = registry
        self._open: dict[str, dict[str, _OpenItem]] = {}
        self._plugins: dict[str, StreamedItems | None] = {}

    def observe(self, event: EventRecord) -> None:
        """Take note of a stored adapter event; a turn's end merges its items."""
        plugin = self._plugin(event.session_id)
        if plugin is None:
            return
        mark = plugin.stream_mark(event.metadata)
        item_id = _item_id(event.metadata)
        if item_id is not None and event.kind in ITEM_EVENT_KINDS:
            items = self._open.setdefault(event.session_id, {})
            if item_id not in items:
                items[item_id] = _OpenItem(
                    event.sequence, mark.turn if mark is not None else None
                )
        if mark is not None and mark.ends_turn and mark.turn is not None:
            # Entries stay until the item itself finishes, so a piece that
            # arrives later still merges from the item's first event.
            self._merge(
                event.session_id,
                plugin,
                [
                    ItemSpan(open_id, item.first_sequence)
                    for open_id, item in self._open.get(event.session_id, {}).items()
                    if item.turn == mark.turn
                ],
            )

    def finish(self, session_id: str, item_id: str) -> None:
        """Merge an item the agent says has finished."""
        item = self._open.get(session_id, {}).pop(item_id, None)
        plugin = self._plugin(session_id)
        if item is None or plugin is None:
            return
        self._merge(session_id, plugin, [ItemSpan(item_id, item.first_sequence)])

    def forget(self, session_id: str) -> None:
        self._open.pop(session_id, None)
        self._plugins.pop(session_id, None)

    def _merge(
        self, session_id: str, plugin: StreamedItems, spans: list[ItemSpan]
    ) -> None:
        if not spans:
            return
        try:
            self._storage.merge_items(session_id, spans, partial(is_piece, plugin))
        except Exception:
            # The events are all still there; only the merge is missing.
            log.exception("failed to merge items", extra={"session_id": session_id})

    def _plugin(self, session_id: str) -> StreamedItems | None:
        if session_id not in self._plugins:
            session = self._storage.get_session(session_id)
            if session is None:
                return None
            self._plugins[session_id] = _streamed_items(self._registry, session)
        return self._plugins[session_id]


def _streamed_items(
    registry: "BackendRegistry", session: SessionRecord
) -> StreamedItems | None:
    try:
        plugin = registry.get(session.backend)
    except KeyError:
        return None
    return plugin if isinstance(plugin, StreamedItems) else None


@dataclass
class _StoredItem:
    first_sequence: int
    last_sequence: int
    turn: str | None = None
    has_piece: bool = False
    rows: int = 0


def finished_item_spans(
    events: Iterable[tuple[int, EventKind, Mapping[str, Any]]],
    plugin: StreamedItems,
    *,
    session_ended: bool,
) -> list[ItemSpan]:
    """The finished items of one session that still hold several events.

    ``events`` are the session's ``(sequence, kind, metadata)`` in order. An item
    has finished when it was completed, its turn ended, a later turn started, or
    the session ended.
    """
    items: dict[tuple[str, EventKind], _StoredItem] = {}
    completed: set[str] = set()
    ended_turns: set[str] = set()
    last_turn_start = 0
    for sequence, kind, metadata in events:
        mark = plugin.stream_mark(metadata)
        item_id = _item_id(metadata)
        if mark is not None:
            if mark.finishes_item and item_id is not None:
                completed.add(item_id)
            if mark.ends_turn and mark.turn is not None:
                ended_turns.add(mark.turn)
            if mark.starts_turn:
                last_turn_start = sequence
        if item_id is None or kind not in ITEM_EVENT_KINDS:
            continue
        item = items.get((item_id, kind))
        if item is None:
            item = items[(item_id, kind)] = _StoredItem(sequence, sequence)
        item.rows += 1
        item.last_sequence = max(sequence, metadata.get(WHOLE_ITEM_KEY, 0))
        if mark is not None:
            item.turn = item.turn or mark.turn
            item.has_piece = item.has_piece or mark.piece

    spans: dict[str, ItemSpan] = {}
    for (item_id, _), item in items.items():
        if item.rows < 2 or not item.has_piece:
            continue
        if not (
            session_ended
            or item_id in completed
            or item.turn in ended_turns
            or last_turn_start > item.last_sequence
        ):
            continue
        span = spans.get(item_id)
        spans[item_id] = ItemSpan(
            item_id,
            (
                min(item.first_sequence, span.first_sequence)
                if span
                else item.first_sequence
            ),
            (
                max(item.last_sequence, span.last_sequence or 0)
                if span
                else item.last_sequence
            ),
            item.rows + (span.rows if span else 0),
        )
    return sorted(spans.values(), key=lambda span: span.first_sequence)


@dataclass
class MaintenanceReport:
    """What ``merge_stored_items`` merged, or would merge."""

    # Sessions holding something to merge.
    sessions: int = 0
    stats: MergeStats = field(default_factory=MergeStats)
    # Sessions whose latest task list had not been recorded.
    todo_pointers: int = 0


def _walk(
    storage: "Storage", session_id: str
) -> Iterator[tuple[int, EventKind, Mapping[str, Any]]]:
    after = 0
    while page := storage.event_marks_page(session_id, after, _WALK_PAGE_ROWS):
        yield from page
        after = page[-1][0]


def _batches(spans: list[ItemSpan], rows: int) -> Iterator[list[ItemSpan]]:
    batch: list[ItemSpan] = []
    held = 0
    for span in spans:
        if batch and held + span.rows > rows:
            yield batch
            batch, held = [], 0
        batch.append(span)
        held += span.rows
    if batch:
        yield batch


def merge_stored_items(
    storage: "Storage",
    registry: "BackendRegistry",
    *,
    apply: bool,
    session_ids: Collection[str] = (),
    on_session: Callable[[str, MergeStats], None] | None = None,
    batch_rows: int = MERGE_BATCH_ROWS,
    pause_seconds: float = MERGE_BATCH_PAUSE_SECONDS,
) -> MaintenanceReport:
    """Merge the finished items of stored sessions, and record each session's
    latest task list.

    Safe beside a running server: items that can still receive events are left
    alone, and each batch is its own short transaction. Stopping it part way
    leaves whole items, merged or not, so running it again finishes the job.
    With ``apply`` false it only counts.
    """
    report = MaintenanceReport()
    unrecorded = set(storage.sessions_without_todo_pointer())
    for session in storage.list_sessions():
        if session_ids and session.id not in session_ids:
            continue
        if session.id in unrecorded:
            report.todo_pointers += 1
            if apply:
                storage.latest_todo_event(session.id)
        plugin = _streamed_items(registry, session)
        if plugin is None:
            continue
        spans = finished_item_spans(
            _walk(storage, session.id),
            plugin,
            session_ended=session.status == SessionStatus.EXITED,
        )
        merged = MergeStats()
        for batch in _batches(spans, batch_rows):
            merged.add(
                storage.merge_items(
                    session.id, batch, partial(is_piece, plugin), apply=apply
                )
            )
            if apply:
                time.sleep(pause_seconds)
        if merged.items:
            report.sessions += 1
            report.stats.add(merged)
            if on_session is not None:
                on_session(session.id, merged)
    return report
