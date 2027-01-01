"""``waypoint maintenance clean-history`` frees space. A client is served what it was,
but for the notes it removes and the last note of each of their turns, which takes
the form the agent stores."""

import asyncio
import base64
import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from history_data import (
    BROKEN,
    ICON,
    PHOTO,
    SHOT,
    claude_result,
    diff_note,
    diff_of,
    message,
    old_history,
    turn_note,
)
from item_stream_harness import append_event, seed_session
from picture_files import b64
from waypoint import attachments as attachment_store
from waypoint import history_cleanup
from waypoint.attachments import AttachmentStore, picture_id
from waypoint.backends.registry import get_registry
from waypoint.history_cleanup import CleanupReport, clean_history
from waypoint.schemas import EventKind, SessionStatus
from waypoint.served_events import ServedEvents
from waypoint.settings import Settings
from waypoint.storage import RowChange, Storage, stored_size
from waypoint.tool_pictures import PictureSkip, ToolPictures

LIMIT = 1_000_000
BIG = b64(b"0" * 2_000_000)
SESSIONS = (
    "codex-done",
    "codex-live",
    "codex-large",
    "claude",
    "opencode",
    "stranger",
)


def _settings(data: Path) -> Settings:
    return Settings(data_dir=data, max_upload_bytes=LIMIT)


def _build(data: Path) -> Storage:
    data.mkdir(parents=True)
    storage = Storage(data / "waypoint.db")
    old_history(storage, big=BIG)
    return storage


def _tools(storage: Storage, data: Path) -> tuple[ToolPictures, AttachmentStore]:
    settings = _settings(data)
    attachments = AttachmentStore(settings.attachments_dir)
    pictures = ToolPictures(storage, get_registry(), attachments, settings)
    return pictures, attachments


def _clean(storage: Storage, data: Path, **kwargs: Any) -> CleanupReport:
    pictures, attachments = _tools(storage, data)
    kwargs.setdefault("apply", True)
    kwargs.setdefault("pause_seconds", 0)
    return clean_history(storage, get_registry(), pictures, attachments, **kwargs)


def _serve(storage: Storage, data: Path, session_id: str, events: list[Any]) -> list:
    pictures, attachments = _tools(storage, data)
    served = ServedEvents(storage, pictures, attachments)
    result = asyncio.run(served.serve(session_id, events))
    return [event.model_dump(mode="json") for event in result]


def _transcript(storage: Storage, data: Path, session_id: str) -> list:
    return _serve(storage, data, session_id, storage.list_events(session_id))


def _paged(storage: Storage, data: Path, session_id: str) -> list:
    """The transcript as paging back two messages at a time shows it."""
    events: list = []
    before = None
    while page := storage.list_events_by_message_count(
        session_id, message_limit=2, before_sequence=before
    ):
        events = _serve(storage, data, session_id, page) + events
        before = page[0].sequence
    return events


def _served_before(data: Path, spare: Path) -> dict[str, list]:
    """What every session serves before a clean-up, served from a copy, as serving
    saves the pictures it takes out."""
    shutil.copytree(data, spare)
    storage = Storage(spare / "waypoint.db")
    served = {}
    for session_id in SESSIONS:
        served[session_id] = _transcript(storage, spare, session_id)
        assert _paged(storage, spare, session_id) == served[session_id]
    storage.close()
    return served


def _is_diff_note(event: dict) -> bool:
    return event["metadata"].get("method") == "turn/diff/updated"


def _turn(event: dict) -> str:
    return event["metadata"]["payload"]["turnId"]


def _assert_same_but_notes(before: list, after: list) -> None:
    kept = {event["id"]: event for event in after}
    assert [event["id"] for event in after] == [
        event["id"] for event in before if event["id"] in kept
    ]
    for index, event in enumerate(before):
        if event["id"] not in kept:
            assert _is_diff_note(event)
            assert any(
                _is_diff_note(later)
                and _turn(later) == _turn(event)
                and later["id"] in kept
                for later in before[index + 1 :]
            )
            continue
        now = kept[event["id"]]
        if not _is_diff_note(event):
            assert now == event
            continue
        metadata = dict(event["metadata"])
        if now["metadata"] != metadata:
            metadata.pop("status", None)
            payload = dict(metadata["payload"])
            if "diff" not in now["metadata"]["payload"]:
                payload.pop("diff", None)
            metadata["payload"] = payload
        assert now == {**event, "metadata": metadata}


def _rows(storage: Storage) -> list[tuple]:
    query = "SELECT id, session_id, sequence, kind, text, metadata FROM events"
    return [tuple(row) for row in storage.connection.execute(f"{query} ORDER BY id")]


def _files(data: Path) -> dict[str, str]:
    root = data / "attachments"
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_nothing_a_client_gets_changes_but_the_removed_notes(tmp_path: Path) -> None:
    data = tmp_path / "data"
    storage = _build(data)
    before = _served_before(data, tmp_path / "before")

    report = _clean(storage, data)

    for session_id in SESSIONS:
        after = _transcript(storage, data, session_id)
        _assert_same_but_notes(before[session_id], after)
        assert _paged(storage, data, session_id) == after
    notes, pictures = report.total.notes, report.total.pictures
    assert (notes.removed, notes.slimmed, notes.kept_whole) == (4, 4, 1)
    assert (pictures.events, pictures.files, pictures.saved_before) == (8, 5, 0)
    assert pictures.skipped == {PictureSkip.TOO_LARGE: 1, PictureSkip.UNREADABLE: 1}
    assert (pictures.unkept_calls, pictures.running) == (1, 0)
    assert report.total.changed == 0


def test_the_rows_keep_no_picture_and_every_picture_is_whole(tmp_path: Path) -> None:
    data = tmp_path / "data"
    storage = _build(data)

    _clean(storage, data)

    pictures, attachments = _tools(storage, data)
    held = {
        "claude": {b64(SHOT)},
        "codex-done": {b64(SHOT), b64(PHOTO)},
    }
    for session_id, encoded in held.items():
        for event in storage.list_events(session_id):
            row = json.dumps(event.metadata) + event.text
            if event.metadata.get("tool_use_id") not in ("too-big", "broken"):
                assert not any(picture in row for picture in encoded)
        specs = [
            spec
            for event in storage.list_events(session_id)
            for spec in event.metadata.get("attachments", [])
        ]
        stored = {}
        for spec in specs:
            resolved = attachments.resolve(session_id, spec["id"])
            assert resolved is not None
            stored[spec["id"]] = resolved[1].read_bytes()
        assert {base64.b64decode(one) for one in encoded} <= set(stored.values())
    rows = {
        event.metadata.get("tool_use_id"): event
        for event in storage.list_events("claude")
    }
    assert BIG in json.dumps(rows["too-big"].metadata)
    assert BROKEN in json.dumps(rows["broken"].metadata)


def test_only_an_ended_turn_loses_its_notes(tmp_path: Path) -> None:
    data = tmp_path / "data"
    storage = _build(data)
    live = _rows(storage)

    _clean(storage, data, session_ids={"codex-live"})

    notes = [
        event
        for event in storage.list_events("codex-live")
        if event.metadata.get("method") == "turn/diff/updated"
    ]
    # The cut turn's last note, then both of the running turn's as they were.
    assert [event.metadata["payload"]["turnId"] for event in notes] == [
        "turn-1",
        "turn-2",
        "turn-2",
    ]
    assert [("diff" in event.metadata["payload"]) for event in notes] == [
        False,
        True,
        True,
    ]
    others = [row for row in _rows(storage) if row[1] != "codex-live"]
    assert others == [row for row in live if row[1] != "codex-live"]


def test_a_removed_sequence_is_not_used_again(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    seed_session(storage, "ended", SessionStatus.EXITED)
    message(storage, "ended", "one")
    message(storage, "ended", "two")
    highest = storage.next_sequence("ended")
    last = storage.list_events("ended")[-1]
    assert last.id is not None

    took = storage.apply_row_changes(
        "ended", [RowChange(last.id, last.sequence, None, None)], seconds=1
    )

    assert took == [True]
    assert storage.next_sequence("ended") == highest


def test_a_diff_of_two_files_goes_where_its_preview_holds_both(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    storage = Storage(data / "waypoint.db")
    seed_session(storage, "ended", SessionStatus.EXITED)
    diff_note(storage, "ended", "turn-1", diff_of("a.py") + diff_of("b.py", 3))
    turn_note(storage, "ended", "turn-1", "turn/completed")

    report = _clean(storage, data)

    note, _ = storage.list_events("ended")
    assert "diff" not in note.metadata["payload"]
    assert len(note.metadata["diff_preview"]["files"]) == 2
    assert report.total.notes.kept_whole == 0


def test_a_running_turn_keeps_its_pictures(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    storage = Storage(data / "waypoint.db")
    seed_session(storage, "live", SessionStatus.RUNNING, backend="claude_code")
    claude_result(storage, "live", "done", [b64(SHOT)])
    append_event(
        storage, "live", EventKind.SYSTEM_NOTE, "Turn completed", {"status": "idle"}
    )
    claude_result(storage, "live", "going", [b64(ICON)])

    report = _clean(storage, data)

    rows = {
        event.metadata.get("tool_use_id"): json.dumps(event.metadata) + event.text
        for event in storage.list_events("live")
    }
    assert b64(SHOT) not in rows["done"]
    assert b64(ICON) in rows["going"]
    pictures = report.total.pictures
    assert (pictures.events, pictures.running) == (1, 1)


@pytest.mark.parametrize("write", ["save_picture", "secure_picture"])
def test_a_picture_that_cannot_be_written_stays_in_its_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write: str
) -> None:
    data = tmp_path / "data"
    storage = _build(data)
    rows = _rows(storage)

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(AttachmentStore, write, refuse)
    report = _clean(storage, data, session_ids={"claude"})

    assert _rows(storage) == rows
    assert report.total.pictures.events == 0
    assert report.total.pictures.skipped[PictureSkip.UNWRITABLE] > 0


def test_a_picture_reaches_the_disk_before_its_row_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    storage = _build(data)
    _, attachments = _tools(storage, data)
    synced: set[Path] = set()
    checked = 0
    sync, apply_row_changes = attachment_store._sync, Storage.apply_row_changes

    def record(path: Path) -> None:
        sync(path)
        synced.add(path)

    def check_then_apply(self: Storage, *args: Any, **kwargs: Any) -> Any:
        nonlocal checked
        for encoded in (b64(SHOT), b64(ICON)):
            saved = attachments.resolve("claude", picture_id(encoded))
            assert saved is not None and saved[1] in synced
        checked += 1
        return apply_row_changes(self, *args, **kwargs)

    monkeypatch.setattr(attachment_store, "_sync", record)
    monkeypatch.setattr(Storage, "apply_row_changes", check_then_apply)
    _clean(storage, data, session_ids={"claude"})

    assert checked == 1


@pytest.mark.parametrize("page_rows, seconds", [(1, None), (None, 0.0)])
def test_small_reads_and_short_transactions_end_the_same(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    page_rows: int | None,
    seconds: float | None,
) -> None:
    data, whole = tmp_path / "data", tmp_path / "whole"
    _build(data).close()
    shutil.copytree(data, whole)
    expected = _clean(Storage(whole / "waypoint.db"), whole)
    if page_rows is not None:
        monkeypatch.setattr(history_cleanup, "_PAGE_ROWS", page_rows)
    storage = Storage(data / "waypoint.db")

    report = _clean(storage, data, **({} if seconds is None else {"seconds": seconds}))

    assert _rows(storage) == _rows(Storage(whole / "waypoint.db"))
    assert _files(data) == _files(whole)
    assert report.total == expected.total


def test_a_dry_run_changes_nothing_and_says_what_a_run_frees(tmp_path: Path) -> None:
    data = tmp_path / "data"
    _build(data).close()
    database = data / "waypoint.db"
    content, files = database.read_bytes(), _files(data)

    viewer = Storage(database, read_only=True)
    predicted = _clean(viewer, data, apply=False)
    viewer.close()

    assert database.read_bytes() == content
    assert _files(data) == files
    storage = Storage(database)
    done = _clean(storage, data)
    assert predicted.total == done.total


def test_the_bytes_freed_are_the_bytes_that_left_the_rows(tmp_path: Path) -> None:
    data = tmp_path / "data"
    storage = _build(data)
    before = sum(stored_size(row[4], row[5]) for row in _rows(storage))

    report = _clean(storage, data)

    after = sum(stored_size(row[4], row[5]) for row in _rows(storage))
    freed = report.total.notes.freed + report.total.pictures.freed
    assert before - after == freed > 0


def test_a_second_run_finds_nothing_left(tmp_path: Path) -> None:
    data = tmp_path / "data"
    storage = _build(data)
    _clean(storage, data)
    rows, files = _rows(storage), _files(data)

    again = _clean(storage, data)

    assert (_rows(storage), _files(data)) == (rows, files)
    assert not again.total.notes
    assert again.total.pictures.events == 0


class Killed(Exception):
    pass


@pytest.mark.parametrize("survives", [0, 1, 4, 9])
def test_a_killed_run_finishes_when_run_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, survives: int
) -> None:
    data, whole = tmp_path / "data", tmp_path / "whole"
    _build(data).close()
    shutil.copytree(data, whole)
    reference = Storage(whole / "waypoint.db")
    _clean(reference, whole)

    monkeypatch.setattr(history_cleanup, "_BATCH_ROWS", 1)
    storage = Storage(data / "waypoint.db")
    apply_row_changes = Storage.apply_row_changes
    calls = 0

    def apply_then_die(self: Storage, *args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        if calls == survives:
            raise Killed
        calls += 1
        return apply_row_changes(self, *args, **kwargs)

    monkeypatch.setattr(Storage, "apply_row_changes", apply_then_die)
    with pytest.raises(Killed):
        _clean(storage, data)
    monkeypatch.setattr(Storage, "apply_row_changes", apply_row_changes)
    _clean(storage, data)

    assert _rows(storage) == _rows(reference)
    assert _files(data) == _files(whole)


def test_a_row_changed_while_read_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    storage = _build(data)
    secure = AttachmentStore.secure_picture

    def merge_meanwhile(self: AttachmentStore, session_id: str, encoded: str) -> None:
        secure(self, session_id, encoded)
        storage.connection.execute(
            "UPDATE events SET text = text || '!' WHERE session_id = 'claude'"
        )
        storage.connection.commit()

    monkeypatch.setattr(AttachmentStore, "secure_picture", merge_meanwhile)
    report = _clean(storage, data, session_ids={"claude"})

    assert (report.total.pictures.events, report.total.changed) == (0, 2)
    assert b64(SHOT) in json.dumps(storage.list_events("claude")[1].metadata)


def test_a_session_deleted_while_cleaned_keeps_no_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    storage = _build(data)
    secure = AttachmentStore.secure_picture

    def delete_meanwhile(self: AttachmentStore, session_id: str, encoded: str) -> None:
        secure(self, session_id, encoded)
        storage.delete_session_record(session_id)

    monkeypatch.setattr(AttachmentStore, "secure_picture", delete_meanwhile)
    # Rows are still to be read when the delete lands.
    monkeypatch.setattr(history_cleanup, "_BATCH_ROWS", 1)
    _clean(storage, data, session_ids={"claude"})

    assert not (data / "attachments" / "claude").exists()


def test_a_damaged_picture_file_is_written_again_before_its_row_changes(
    tmp_path: Path,
) -> None:
    data = tmp_path / "data"
    storage = _build(data)
    # A read saves the picture; then its file is cut short.
    _transcript(storage, data, "claude")
    _, attachments = _tools(storage, data)
    saved = attachments.save_picture("claude", encoded=b64(SHOT), mime="image/png")
    resolved = attachments.resolve("claude", saved.id)
    assert resolved is not None
    resolved[1].write_bytes(b"cut")

    report = _clean(storage, data, session_ids={"claude"})

    assert resolved[1].read_bytes() == SHOT
    assert report.total.pictures.saved_before == 2
