"""Merging a streamed item's events into one once the item has finished."""

import asyncio
import logging
import time
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from waypoint.backends.base import StreamedItems, StreamMark
from waypoint.backends.registry import BackendRegistry
from waypoint.events import ITEM_EVENT_KINDS, metadata_item_id
from waypoint.schemas import EventRecord, SessionRecord, SessionStatus
from waypoint.storage import EventMark, ItemSpan, LockBudget, MergeStats, Storage

log = logging.getLogger(__name__)

# A server whose ``/health`` lacks this ignores the sequence floor.
MERGES_ITEMS_HEALTH_KEY = "merges_streamed_items"

# Events per maintenance transaction, which blocks the server's writes; a larger
# item is a batch of its own.
MERGE_BATCH_ROWS = 1000
# Lets the server's writes in between batches.
MERGE_BATCH_PAUSE_SECONDS = 0.05
# What a maintenance transaction may do while it holds the write lock beside a
# running server, which gives up on the lock after 5 seconds. An item's write
# grows with its bytes and the rows it replaces: 60 MB took 1.2 s at the slowest
# measured, and a row about 7 microseconds (200,000 of them, 1.4 s).
MERGE_LOCK_BUDGET = LockBudget(seconds=2.0, bytes=64 * 2**20, rows=200_000)
# How many sequences back a new live item is looked for among stored events. A
# server restart ends a stream, so an event of it stored earlier is a few
# sequences back at most.
_HEAD_LOOKBACK_SEQUENCES = 1000
_WALK_PAGE_ROWS = 5000


def is_piece(plugin: StreamedItems, event: EventRecord) -> bool:
    return plugin.stream_mark(event.metadata).piece


@dataclass
class _LiveItem:
    # Where every merge of the item starts.
    first_sequence: int
    # The end of this turn merges the item.
    turn: str | None
    # Whether it began while this server was watching. One that did not is left to
    # the maintenance command, which reads the whole session.
    watched_from_start: bool
    # Whether events have arrived since the item was last merged.
    unmerged: bool = True


class ItemStreams:
    """Merges the items of running sessions as they finish.

    A finished item stays remembered until its session exits, as a command can
    outlive its turn and every merge of an item starts at its first event. A
    restart forgets them all, and ``waypoint maintenance merge-streamed-events``
    covers what is left.
    """

    def __init__(self, storage: Storage, registry: BackendRegistry) -> None:
        self._storage = storage
        self._registry = registry
        self._items: defaultdict[str, dict[str, _LiveItem]] = defaultdict(dict)
        self._plugins: dict[str, StreamedItems | None] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        # The sequence of the first item event seen of each session.
        self._watched_from: dict[str, int] = {}

    def attach(self, loop: asyncio.AbstractEventLoop) -> None:
        """Merge a session's items when it exits, and forget it when it is
        deleted. ``loop`` runs both."""
        self._loop = loop
        self._storage.add_session_write_listener(self)

    def detach(self) -> None:
        self._loop = None
        self._storage.remove_session_write_listener(self)

    def on_write(self, session_id: str, written: Mapping[str, Any]) -> None:
        if written.get("deleted"):
            self._hand_off(self._forget, session_id)
        elif written.get("status") == SessionStatus.EXITED:
            self._hand_off(self._end, session_id)

    def on_event(self, session_id: str, metadata: Mapping[str, Any]) -> None:
        if metadata.get("status") == SessionStatus.EXITED:
            self._hand_off(self._end, session_id)

    def _hand_off(self, call: Callable[[str], None], session_id: str) -> None:
        # A listener runs on any thread with the storage lock held.
        if (loop := self._loop) is not None:
            with suppress(RuntimeError):  # the loop is closed
                loop.call_soon_threadsafe(call, session_id)

    def _end(self, session_id: str) -> None:
        """Merge the open items of a session that exited: they will not finish."""
        if (plugin := self._plugin(session_id)) is not None:
            self._merge(session_id, plugin, self._items.get(session_id, {}))
        self._forget(session_id)

    def observe(self, event: EventRecord) -> None:
        """Take note of a stored adapter event; a turn's end merges its items."""
        plugin = self._plugin(event.session_id)
        if plugin is None:
            return
        mark = plugin.stream_mark(event.metadata)
        item_id = metadata_item_id(event.metadata)
        if item_id is not None and event.kind in ITEM_EVENT_KINDS:
            items = self._items[event.session_id]
            if (item := items.get(item_id)) is None:
                items[item_id] = _LiveItem(
                    event.sequence,
                    mark.turn,
                    self._began_in_view(event.session_id, item_id, event.sequence),
                )
            else:
                item.unmerged = True
        if mark.ends_turn and mark.turn is not None:
            self._merge(
                event.session_id,
                plugin,
                {
                    live_id: item
                    for live_id, item in self._items.get(event.session_id, {}).items()
                    if item.turn == mark.turn
                },
            )

    def finish(self, session_id: str, item_id: str) -> None:
        """Merge an item the agent says has finished."""
        item = self._items.get(session_id, {}).get(item_id)
        plugin = self._plugin(session_id)
        if item is not None and plugin is not None:
            self._merge(session_id, plugin, {item_id: item})

    def _began_in_view(self, session_id: str, item_id: str, sequence: int) -> bool:
        """Whether no event of a new item was stored before this server saw its
        first. Every item event stored since the server began watching the session
        was seen, so only the first sequences after that need a look."""
        watched_from = self._watched_from.setdefault(session_id, sequence)
        return sequence - watched_from >= _HEAD_LOOKBACK_SEQUENCES or not (
            self._storage.has_item_events_before(
                session_id, item_id, sequence, _HEAD_LOOKBACK_SEQUENCES
            )
        )

    def _forget(self, session_id: str) -> None:
        self._items.pop(session_id, None)
        self._plugins.pop(session_id, None)
        self._watched_from.pop(session_id, None)

    def _merge(
        self, session_id: str, plugin: StreamedItems, items: dict[str, _LiveItem]
    ) -> None:
        merging = {
            item_id: item
            for item_id, item in items.items()
            if item.unmerged and item.watched_from_start
        }
        if not merging:
            return
        for item in merging.values():
            item.unmerged = False
        try:
            self._storage.merge_items(
                session_id,
                [
                    ItemSpan(item_id, item.first_sequence)
                    for item_id, item in merging.items()
                ],
                partial(is_piece, plugin),
            )
        except Exception:
            # A failed merge loses nothing, and the next finish tries again.
            for item in merging.values():
                item.unmerged = True
            log.exception("failed to merge items", extra={"session_id": session_id})

    def _plugin(self, session_id: str) -> StreamedItems | None:
        if session_id not in self._plugins:
            session = self._storage.get_session(session_id)
            if session is None:
                return None
            self._plugins[session_id] = _streamed_items(self._registry, session)
        return self._plugins[session_id]


def _streamed_items(
    registry: BackendRegistry, session: SessionRecord
) -> StreamedItems | None:
    try:
        plugin = registry.get(session.backend)
    except KeyError:
        return None
    return plugin if isinstance(plugin, StreamedItems) else None


@dataclass
class TurnProgress:
    """The turns a walk over a session's events has seen end or start, which says
    what a turn can no longer add to."""

    ended: set[str] = field(default_factory=set)
    # The sequence of the last event that started a turn.
    last_start: int = 0

    def note(self, sequence: int, mark: StreamMark) -> None:
        if mark.ends_turn and mark.turn is not None:
            self.ended.add(mark.turn)
        if mark.starts_turn:
            self.last_start = sequence

    def over(self, turn: str | None, last_sequence: int) -> bool:
        """Whether ``turn`` ended, or another started after ``last_sequence``."""
        return turn in self.ended or self.last_start > last_sequence


@dataclass
class _StoredItem:
    # The sequence of the item's first event of any kind.
    first_sequence: int
    # The sequence of its last.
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
    items: dict[str, _StoredItem] = {}
    completed: set[str] = set()
    turns = TurnProgress()
    for sequence, kind, metadata in events:
        mark = plugin.stream_mark(metadata)
        item_id = metadata_item_id(metadata)
        if mark.finishes_item and item_id is not None:
            completed.add(item_id)
        turns.note(sequence, mark)
        if item_id is None or kind not in ITEM_EVENT_KINDS:
            continue
        if (item := items.get(item_id)) is None:
            item = items[item_id] = _StoredItem(sequence, sequence)
        item.rows += 1
        item.last_sequence = sequence
        item.turn = item.turn or mark.turn
        item.has_piece = item.has_piece or mark.piece

    ended = session_ended()
    return [
        ItemSpan(item_id, item.first_sequence, item.last_sequence, item.rows)
        for item_id, item in items.items()
        if item.rows >= 2
        and item.has_piece
        and (ended or item_id in completed or turns.over(item.turn, item.last_sequence))
    ]


@dataclass
class MaintenanceReport:
    """What ``merge_stored_items`` merged, or would merge."""

    # Sessions holding something to merge.
    sessions: int = 0
    # What was merged across them.
    stats: MergeStats = field(default_factory=MergeStats)
    # Sessions not yet searched for a task list.
    todo_pointers: int = 0


def _walk(storage: Storage, session_id: str) -> Iterator[EventMark]:
    after = 0
    while page := storage.event_marks_page(session_id, after, _WALK_PAGE_ROWS):
        yield from page
        after = page[-1].sequence


def has_exited(storage: Storage, session_id: str) -> bool:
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
    storage: Storage,
    registry: BackendRegistry,
    *,
    apply: bool,
    session_ids: Collection[str] = (),
    on_session: Callable[[str, MergeStats], None] | None = None,
    budget: LockBudget | None = MERGE_LOCK_BUDGET,
    batch_rows: int = MERGE_BATCH_ROWS,
    pause_seconds: float = MERGE_BATCH_PAUSE_SECONDS,
) -> MaintenanceReport:
    """Merge the finished items of stored sessions and record each session's
    latest task list; with ``apply`` false, only count.

    Safe beside a running server, and a stopped run finishes when run again.
    ``budget`` keeps each transaction short for that server; the items it defers
    are merged by a run with ``budget`` unset, once no server writes.
    """
    report = MaintenanceReport()
    unrecorded = set(storage.sessions_without_todo_pointer())
    for session in storage.list_sessions():
        if session_ids and session.id not in session_ids:
            continue
        if session.id in unrecorded:
            report.todo_pointers += 1
            if apply:
                # Reading it records it.
                storage.latest_todo_event(session.id)
        plugin = _streamed_items(registry, session)
        if plugin is None:
            continue
        spans = finished_item_spans(
            _walk(storage, session.id),
            plugin,
            session_ended=partial(has_exited, storage, session.id),
        )
        merged = MergeStats()
        for batch in _batches(spans, batch_rows):
            pending = batch
            while pending:
                result = storage.merge_items(
                    session.id,
                    pending,
                    partial(is_piece, plugin),
                    apply=apply,
                    budget=budget,
                )
                merged.add(result.stats)
                pending = result.left
                if apply:
                    time.sleep(pause_seconds)
        if merged.items or merged.deferred:
            report.sessions += 1
            report.stats.add(merged)
            if on_session is not None:
                on_session(session.id, merged)
    return report
