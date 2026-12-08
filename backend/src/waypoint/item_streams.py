"""Merging a streamed item's events into one once the item has finished.

An agent whose items arrive as many events implements ``StreamedItems``; its
``stream_mark`` says, for a live or a stored event, which events are pieces of an
item and which show that an item can receive no more. ``ItemStreams`` merges
items as the running backend sees them finish; ``finished_item_spans`` finds the
finished items of a stored session.
"""

import logging
import time
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING

from waypoint.backends.base import StreamedItems
from waypoint.events import (
    ITEM_EVENT_KINDS,
    WHOLE_ITEM_KEY,
    EventMark,
    ItemSpan,
    MergeStats,
    metadata_item_id,
)
from waypoint.schemas import EventKind, EventRecord, SessionRecord, SessionStatus

if TYPE_CHECKING:
    from waypoint.backends.registry import BackendRegistry
    from waypoint.storage import Storage

log = logging.getLogger(__name__)

# The key a server's ``/health`` carries when it merges finished items.
MERGES_ITEMS_HEALTH_KEY = "merges_streamed_items"

# The events one maintenance transaction replaces at most, unless one item holds
# more: the write lock is held for a batch, and the server waits for it.
MERGE_BATCH_ROWS = 1000
# How long the maintenance run leaves the database alone between batches.
MERGE_BATCH_PAUSE_SECONDS = 0.05
# How many events the maintenance walk reads at a time.
_WALK_PAGE_ROWS = 5000


def is_piece(plugin: StreamedItems, event: EventRecord) -> bool:
    mark = plugin.stream_mark(event.metadata)
    return mark is not None and mark.piece


@dataclass
class _OpenItem:
    # The sequence of the item's first event.
    first_sequence: int
    # The turn the item streams in.
    turn: str | None
    # Whether events have arrived since the item was last merged.
    unmerged: bool = True


class ItemStreams:
    """Merges the items of running sessions as they finish.

    It remembers where each item of a session's current turn starts, so a merge
    reads only that item's stretch of the transcript, and one that follows a late
    event still starts at the item's first. The memory lasts as long as the
    backend: a restart ends the agent processes, and with them their items, which
    ``waypoint maintenance merge-streamed-events`` then covers.
    """

    def __init__(self, storage: "Storage", registry: "BackendRegistry") -> None:
        self._storage = storage
        self._registry = registry
        self._open: defaultdict[str, dict[str, _OpenItem]] = defaultdict(dict)
        self._plugins: dict[str, StreamedItems | None] = {}

    def observe(self, event: EventRecord) -> None:
        """Take note of a stored adapter event; a turn's end merges its items."""
        plugin = self._plugin(event.session_id)
        if plugin is None:
            return
        mark = plugin.stream_mark(event.metadata)
        turn = mark.turn if mark is not None else None
        if mark is not None and mark.starts_turn:
            # Nothing more reaches an earlier turn's items.
            self._open[event.session_id] = {
                item_id: item
                for item_id, item in self._open[event.session_id].items()
                if item.turn == turn
            }
        item_id = metadata_item_id(event.metadata)
        if item_id is not None and event.kind in ITEM_EVENT_KINDS:
            items = self._open[event.session_id]
            if (item := items.get(item_id)) is None:
                items[item_id] = _OpenItem(event.sequence, turn)
            else:
                item.unmerged = True
        if mark is not None and mark.ends_turn and turn is not None:
            self._merge(
                event.session_id,
                plugin,
                {
                    open_id: item
                    for open_id, item in self._open.get(event.session_id, {}).items()
                    if item.turn == turn
                },
            )

    def finish(self, session_id: str, item_id: str) -> None:
        """Merge an item the agent says has finished."""
        item = self._open.get(session_id, {}).get(item_id)
        plugin = self._plugin(session_id)
        if item is not None and plugin is not None:
            self._merge(session_id, plugin, {item_id: item})

    def forget(self, session_id: str) -> None:
        self._open.pop(session_id, None)
        self._plugins.pop(session_id, None)

    def _merge(
        self, session_id: str, plugin: StreamedItems, items: dict[str, _OpenItem]
    ) -> None:
        spans: list[ItemSpan] = []
        for item_id, item in items.items():
            if item.unmerged:
                item.unmerged = False
                spans.append(ItemSpan(item_id, item.first_sequence))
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
    # The sequence of the item's first event.
    first_sequence: int
    # The sequence of its last, counting what a merged event holds.
    last_sequence: int
    # The turn it streamed in, where an event of it names one.
    turn: str | None = None
    # Whether any of its events is a streamed piece.
    has_piece: bool = False
    # How many events it is stored as.
    rows: int = 0


def finished_item_spans(
    events: Iterable[EventMark],
    plugin: StreamedItems,
    *,
    session_ended: Callable[[], bool],
) -> list[ItemSpan]:
    """The finished items of one session that still hold several events.

    ``events`` are the session's, in order. An item has finished when it was
    completed, its turn ended, a later turn started, or the session ended.
    ``session_ended`` is asked once ``events`` are read, so a session resumed
    during a long walk counts as running.
    """
    items: dict[tuple[str, EventKind], _StoredItem] = {}
    completed: set[str] = set()
    ended_turns: set[str] = set()
    last_turn_start = 0
    for sequence, kind, metadata in events:
        mark = plugin.stream_mark(metadata)
        item_id = metadata_item_id(metadata)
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

    ended = session_ended()
    spans: dict[str, ItemSpan] = {}
    for (item_id, _), item in items.items():
        if item.rows < 2 or not item.has_piece:
            continue
        if not (
            ended
            or item_id in completed
            or item.turn in ended_turns
            or last_turn_start > item.last_sequence
        ):
            continue
        if (span := spans.get(item_id)) is None:
            spans[item_id] = ItemSpan(
                item_id, item.first_sequence, item.last_sequence, item.rows
            )
        else:
            spans[item_id] = ItemSpan(
                item_id,
                min(item.first_sequence, span.first_sequence),
                max(item.last_sequence, span.last_sequence or 0),
                item.rows + span.rows,
            )
    return sorted(spans.values(), key=lambda span: span.first_sequence)


@dataclass
class MaintenanceReport:
    """What ``merge_stored_items`` merged, or would merge."""

    # Sessions holding something to merge.
    sessions: int = 0
    # What was merged across them.
    stats: MergeStats = field(default_factory=MergeStats)
    # Sessions whose latest task list had not been recorded.
    todo_pointers: int = 0


def _walk(storage: "Storage", session_id: str) -> Iterator[EventMark]:
    after = 0
    while page := storage.event_marks_page(session_id, after, _WALK_PAGE_ROWS):
        yield from page
        after = page[-1].sequence


def _has_exited(storage: "Storage", session_id: str) -> bool:
    session = storage.get_session(session_id)
    return session is not None and session.status == SessionStatus.EXITED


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
            session_ended=partial(_has_exited, storage, session.id),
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
