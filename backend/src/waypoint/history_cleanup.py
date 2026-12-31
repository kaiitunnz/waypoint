"""Freeing the space old history takes: ``waypoint maintenance clean-history``.

Two kinds of stored event are larger than they need to be: a turn's note stored
again at each change to it (``SupersededTurnNotes``), and a tool result that
still holds its pictures as base64 (``ResultPictures``). Nothing a client is
served changes, apart from the removed notes.
"""

import json
import logging
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field, fields
from typing import Any, Self

from waypoint.attachments import AttachmentStore, picture_id
from waypoint.backends.base import ResultPictures, SupersededTurnNotes
from waypoint.backends.pictures import InlinePicture, PictureSplit
from waypoint.backends.registry import BackendRegistry
from waypoint.item_streams import (
    MERGE_BATCH_PAUSE_SECONDS,
    MERGE_LOCK_BUDGET,
    has_exited,
)
from waypoint.schemas import AttachmentSpec, SessionRecord, SessionStatus
from waypoint.storage import RowChange, Storage, StoredRow, stored_size
from waypoint.tool_pictures import (
    PictureSkip,
    ToolPictures,
    keeps_pictures,
    served_metadata,
)

log = logging.getLogger(__name__)

# What one transaction handles. A single larger row is a batch of its own.
_BATCH_BYTES = 8 * 2**20
_BATCH_ROWS = 500
# What a read holds in memory at once, beyond its last row.
_PAGE_BYTES = 16 * 2**20
_PAGE_ROWS = 2000

# A session with one of these statuses may be in a turn, and one of these events
# ends it.
_ACTIVE = frozenset(
    {SessionStatus.STARTING, SessionStatus.RUNNING, SessionStatus.WAITING_INPUT}
)
_TURN_ENDS = frozenset(
    {
        SessionStatus.IDLE,
        SessionStatus.INTERRUPTED,
        SessionStatus.ERROR,
        SessionStatus.EXITED,
    }
)


@dataclass
class _Counts:
    def add(self, other: Self) -> None:
        for each in fields(self):
            setattr(
                self,
                each.name,
                getattr(self, each.name) + getattr(other, each.name),
            )

    def __bool__(self) -> bool:
        return any(getattr(self, each.name) for each in fields(self))


@dataclass
class NoteCounts(_Counts):
    # Superseded notes deleted.
    removed: int = 0
    # Last notes rewritten as they are stored today.
    slimmed: int = 0
    # Last notes still holding content their preview shows only part of.
    kept_whole: int = 0
    # Stored bytes freed.
    freed: int = 0


@dataclass
class PictureCounts(_Counts):
    # Events rewritten without their pictures.
    events: int = 0
    # Stored bytes freed.
    freed: int = 0
    # Picture files written, and their bytes.
    files: int = 0
    file_bytes: int = 0
    # Pictures whose file was there already.
    saved_before: int = 0
    # Events left as they are, by why.
    too_large: int = 0
    unreadable: int = 0
    unwritable: int = 0
    # Calls holding a picture that no result of the session keeps.
    unkept_calls: int = 0
    # Events of a turn that may still run.
    running: int = 0


@dataclass
class SessionCleanup:
    notes: NoteCounts = field(default_factory=NoteCounts)
    pictures: PictureCounts = field(default_factory=PictureCounts)
    # Changes dropped because their row changed after it was read.
    changed: int = 0

    def __bool__(self) -> bool:
        return bool(self.notes) or bool(self.pictures) or bool(self.changed)


@dataclass
class CleanupReport:
    total: SessionCleanup = field(default_factory=SessionCleanup)
    # Sessions with something to clean or left alone.
    note_sessions: int = 0
    picture_sessions: int = 0
    # What the agents call their superseded notes.
    note_names: set[str] = field(default_factory=set)


@dataclass
class _Pending:
    change: RowChange
    # "removed" or "slimmed" for a note; "" for a result without its pictures.
    note: str = ""
    holds_more: bool = False
    # Pictures whose base64 the change drops.
    pictures: list[InlinePicture] = field(default_factory=list)


@dataclass(frozen=True)
class _NoteState:
    id: int
    sequence: int
    size: int


class _SessionCleaner:
    """Cleans one session, applying changes as they fill a transaction."""

    def __init__(
        self,
        storage: Storage,
        pictures: ToolPictures,
        attachments: AttachmentStore,
        session: SessionRecord,
        *,
        notes: SupersededTurnNotes | None,
        reads_pictures: bool,
        apply: bool,
        seconds: float,
        pause_seconds: float,
    ) -> None:
        self._storage = storage
        self._pictures = pictures
        self._attachments = attachments
        self._session = session
        self._id = session.id
        self._notes = notes
        self._reads_pictures = reads_pictures
        self._apply = apply
        self._seconds = seconds
        self._pause = pause_seconds
        self.counts = SessionCleanup()
        self._batch: list[_Pending] = []
        self._held = 0
        # Pictures saved for this session in this run, or that a dry run would.
        self._kept: set[str] = set()
        self._calls: list[int] = []
        self._turns: dict[str, list[_NoteState]] = {}
        self._ended_turns: set[str] = set()
        self._last_turn_start = 0
        # Rows after this sequence may be in a turn that still runs.
        self._open_after: int | None = None
        # Set once the session is deleted, which ends its cleaning.
        self._gone = False

    def run(self) -> None:
        if self._reads_pictures and self._session.status in _ACTIVE:
            end = self._storage.last_turn_end_sequence(self._id, _TURN_ENDS)
            self._open_after = end or 0
        after: tuple[int, int] | None = None
        while not self._gone and (
            rows := self._storage.event_rows_page(
                self._id, after, max_rows=_PAGE_ROWS, max_bytes=_PAGE_BYTES
            )
        ):
            for row in rows:
                self._read(row)
            after = (rows[-1].sequence, rows[-1].id)
        self._clean_notes()
        self._clean_calls()
        self._flush()

    def _read(self, row: StoredRow) -> None:
        # A row without a payload holds no picture, and only the agent's own
        # turns need every row's marks.
        if self._notes is None and '"payload"' not in row.metadata:
            return
        metadata: dict[str, Any] = json.loads(row.metadata)
        if self._notes is not None:
            self._read_note(self._notes, row, metadata)
        if not self._reads_pictures:
            return
        split = self._pictures.split(self._id, row.text, metadata)
        if split is None:
            return
        if self._open_after is not None and row.sequence > self._open_after:
            self.counts.pictures.running += 1
        elif not keeps_pictures(row.kind):
            # Read again once every result of the session has been.
            self._calls.append(row.id)
        else:
            self._clean_result(row, split)

    def _read_note(
        self, notes: SupersededTurnNotes, row: StoredRow, metadata: dict[str, Any]
    ) -> None:
        mark = notes.stream_mark(metadata)
        if mark.ends_turn and mark.turn is not None:
            self._ended_turns.add(mark.turn)
        if mark.starts_turn:
            self._last_turn_start = row.sequence
        if (turn := notes.superseded_note_turn(metadata)) is not None:
            size = stored_size(row.text, row.metadata)
            self._turns.setdefault(turn, []).append(
                _NoteState(row.id, row.sequence, size)
            )

    def _clean_notes(self) -> None:
        """Delete all but the last note of each turn that is over, and store that
        one as the agent does today."""
        if (notes := self._notes) is None or not self._turns:
            return
        ended = has_exited(self._storage, self._id)
        for turn, states in self._turns.items():
            if not (
                ended
                or turn in self._ended_turns
                or self._last_turn_start > states[-1].sequence
            ):
                continue
            for state in states[:-1]:
                self._pend(
                    _Pending(
                        RowChange(state.id, state.sequence, None, None, state.size),
                        note="removed",
                    )
                )
            if (row := self._storage.event_row(self._id, states[-1].id)) is None:
                continue
            if (slim := notes.slim_note(json.loads(row.metadata))) is not None:
                self._pend(
                    _Pending(
                        _rewrite(row, row.text, slim.metadata),
                        note="slimmed",
                        holds_more=slim.holds_more,
                    )
                )

    def _clean_result(self, row: StoredRow, split: PictureSplit) -> None:
        kept = [self._keep(picture) for picture in split.pictures]
        for skip in kept:
            if isinstance(skip, PictureSkip):
                counts = self.counts.pictures
                counts.too_large += skip == PictureSkip.TOO_LARGE
                counts.unreadable += skip == PictureSkip.UNREADABLE
                counts.unwritable += skip == PictureSkip.UNWRITABLE
                return
        specs = [spec for spec in kept if isinstance(spec, AttachmentSpec)]
        self._strip(row, split, specs)

    def _clean_calls(self) -> None:
        """Take the pictures out of calls whose every picture a result keeps: what
        a client is served of a call saves nothing."""
        for event_id in self._calls:
            row = self._storage.event_row(self._id, event_id)
            if row is None:
                continue
            split = self._pictures.split(self._id, row.text, json.loads(row.metadata))
            if split is None:
                continue
            if all(self._is_kept(picture) for picture in split.pictures):
                self._strip(row, split, [])
            else:
                self.counts.pictures.unkept_calls += 1

    def _strip(
        self, row: StoredRow, split: PictureSplit, specs: list[AttachmentSpec]
    ) -> None:
        metadata = served_metadata(split, specs)
        change = _rewrite(row, split.text, metadata)
        if change.after != change.before:
            self._pend(_Pending(change, pictures=split.pictures))

    def _keep(self, picture: InlinePicture) -> AttachmentSpec | PictureSkip:
        """Save a picture, or on a dry run see what saving it would do."""
        digest = picture_id(picture.encoded)
        if self._apply:
            new = self._attachments.resolve(self._id, digest) is None
            outcome = self._pictures.keep(self._id, picture)
            if isinstance(outcome, PictureSkip):
                return outcome
            spec = outcome
        else:
            found = self._pictures.preview(self._id, picture)
            if isinstance(found, PictureSkip):
                return found
            spec, saved = found
            new = not saved
        if digest not in self._kept:
            self._kept.add(digest)
            counts = self.counts.pictures
            if new:
                counts.files += 1
                counts.file_bytes += spec.size
            else:
                counts.saved_before += 1
        return spec

    def _is_kept(self, picture: InlinePicture) -> bool:
        digest = picture_id(picture.encoded)
        return (
            digest in self._kept
            or self._attachments.resolve(self._id, digest) is not None
        )

    def _pend(self, pending: _Pending) -> None:
        self._batch.append(pending)
        self._held += pending.change.size
        if len(self._batch) >= _BATCH_ROWS or self._held >= _BATCH_BYTES:
            self._flush()

    def _flush(self) -> None:
        batch, self._batch, self._held = self._batch, [], 0
        if not batch or self._gone:
            return
        if not self._apply:
            for pending in batch:
                self._count(pending)
            return
        batch = [pending for pending in batch if self._secure(pending)]
        while batch:
            applied, left = self._storage.apply_row_changes(
                self._id,
                [pending.change for pending in batch],
                seconds=self._seconds,
            )
            done = batch[: len(batch) - len(left)]
            took = {change.id for change in applied}
            for pending in done:
                if pending.change.id in took:
                    self._count(pending)
                else:
                    self.counts.changed += 1
            batch = batch[len(done) :]
            # Lets the server's writes in between batches.
            time.sleep(self._pause)
        # A delete that ran meanwhile must not leave what was just written.
        if self._storage.get_session(self._id) is None:
            self._attachments.discard(self._id)
            self._gone = True

    def _secure(self, pending: _Pending) -> bool:
        """Put the pictures a change drops safely on disk, before it does."""
        try:
            for picture in pending.pictures:
                self._attachments.secure_picture(self._id, picture.encoded)
        except (OSError, ValueError) as error:
            log.warning("cannot keep a picture of %s: %s", self._id, error)
            self.counts.pictures.unwritable += 1
            return False
        return True

    def _count(self, pending: _Pending) -> None:
        change = pending.change
        freed = change.size - (stored_size(*change.after) if change.after else 0)
        if not pending.note:
            self.counts.pictures.events += 1
            self.counts.pictures.freed += freed
            return
        notes = self.counts.notes
        notes.removed += pending.note == "removed"
        notes.slimmed += pending.note == "slimmed"
        notes.kept_whole += pending.holds_more
        notes.freed += freed


def _rewrite(row: StoredRow, text: str, metadata: dict[str, Any]) -> RowChange:
    return RowChange(
        row.id,
        row.sequence,
        (row.text, row.metadata),
        (text, json.dumps(metadata)),
        stored_size(row.text, row.metadata),
    )


def clean_history(
    storage: Storage,
    registry: BackendRegistry,
    pictures: ToolPictures,
    attachments: AttachmentStore,
    *,
    apply: bool,
    session_ids: Collection[str] = (),
    on_session: Callable[[str, SessionCleanup], None] | None = None,
    seconds: float = MERGE_LOCK_BUDGET.seconds,
    pause_seconds: float = MERGE_BATCH_PAUSE_SECONDS,
) -> CleanupReport:
    """Clean the history of stored sessions; with ``apply`` false, only count.

    Safe beside a running server, and a stopped run finishes when run again: each
    change is one row, written in short transactions, and a picture is on disk
    before the row that held it changes.
    """
    report = CleanupReport()
    for session in storage.list_sessions():
        if session_ids and session.id not in session_ids:
            continue
        try:
            plugin = registry.get(session.backend)
        except KeyError:
            continue
        notes = plugin if isinstance(plugin, SupersededTurnNotes) else None
        reads_pictures = isinstance(plugin, ResultPictures)
        if notes is None and not reads_pictures:
            continue
        cleaner = _SessionCleaner(
            storage,
            pictures,
            attachments,
            session,
            notes=notes,
            reads_pictures=reads_pictures,
            apply=apply,
            seconds=seconds,
            pause_seconds=pause_seconds,
        )
        cleaner.run()
        counts = cleaner.counts
        if not counts:
            continue
        report.total.notes.add(counts.notes)
        report.total.pictures.add(counts.pictures)
        report.total.changed += counts.changed
        report.note_sessions += bool(counts.notes)
        report.picture_sessions += bool(counts.pictures)
        if counts.notes and notes is not None:
            report.note_names.add(notes.superseded_note_name)
        if on_session is not None:
            on_session(session.id, counts)
    return report
