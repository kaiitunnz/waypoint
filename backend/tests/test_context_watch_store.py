"""The durable watch rows, their summaries on session records, and the storage
write listener the watch service hangs off."""

import threading
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from session_deletion import delete_session
from waypoint.context_watch.contracts import Pair, WatchConfig, WatchRecord
from waypoint.schemas import (
    AWAITING_ANSWER_KEY,
    ContextWatchGrounding,
    ContextWatchPhase,
    EventKind,
    EventRecord,
    SessionContextUsage,
    SessionRecord,
    SessionSource,
    SessionStatus,
)
from waypoint.storage import Storage


def _session(storage: Storage, session_id: str) -> None:
    now = datetime.now(UTC)
    storage.create_session(
        SessionRecord(
            id=session_id,
            backend="codex",
            source=SessionSource.MANAGED,
            title=session_id,
            cwd="/tmp",
            status=SessionStatus.IDLE,
            created_at=now,
            updated_at=now,
            last_event_at=now,
            raw_log_path="/tmp/raw.log",
            structured_log_path="/tmp/events.jsonl",
        )
    )


def _event(session_id: str, **metadata: Any) -> EventRecord:
    return EventRecord(
        session_id=session_id,
        ts=datetime.now(UTC),
        kind=EventKind.SYSTEM_NOTE,
        text="note",
        metadata=metadata,
        sequence=1,
    )


class Listener:
    """Records what the storage reports."""

    def __init__(self, storage: Storage) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        # Which method each call came through.
        self.methods: list[str] = []
        storage.add_session_write_listener(self)

    def on_write(self, session_id: str, written: Mapping[str, Any]) -> None:
        self.methods.append("on_write")
        self.calls.append((session_id, dict(written)))

    def on_event(self, session_id: str, metadata: Mapping[str, Any]) -> None:
        self.methods.append("on_event")
        written: dict[str, Any] = {"status": metadata["status"]}
        if metadata.get(AWAITING_ANSWER_KEY):
            written["awaiting_answer"] = True
        self.calls.append((session_id, written))


class FailingListener(Listener):
    def on_write(self, session_id: str, written: Mapping[str, Any]) -> None:
        raise RuntimeError("boom")

    def on_event(self, session_id: str, metadata: Mapping[str, Any]) -> None:
        raise RuntimeError("boom")


class ThreadListener(Listener):
    def __init__(self, storage: Storage) -> None:
        super().__init__(storage)
        self.threads: list[int] = []

    def on_write(self, session_id: str, written: Mapping[str, Any]) -> None:
        self.threads.append(threading.get_ident())


def test_a_watch_round_trips_and_shows_on_the_session_record(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "w.db")
    _session(storage, "t")
    assert storage.get_session("t").context_watch is None  # type: ignore[union-attr]

    record = WatchRecord(
        target_id="t",
        config=WatchConfig(lead_id="l", handoff="notes.md", prompts={"alert": "x"}),
    )
    storage.context_watches.save(record)

    session = storage.get_session("t")
    assert session is not None and session.context_watch is not None
    assert session.context_watch.lead_id == "l"
    assert session.context_watch.phase is ContextWatchPhase.NORMAL
    assert session.context_watch.overrides == ["alert"]
    assert storage.context_watches.get("t") == record
    assert [s.id for s in storage.list_sessions() if s.context_watch] == ["t"]

    record.state.phase.phase = ContextWatchPhase.COMPACTING
    record.state.pair = Pair(
        grounding=ContextWatchGrounding.PARK,
        command="/compact",
        deadline_at=9.0,
        after_compact=True,
    )
    storage.context_watches.save(record)
    assert storage.context_watches.get("t") == record


def test_a_watch_survives_reopening_the_database(tmp_path: Path) -> None:
    path = tmp_path / "w.db"
    storage = Storage(path)
    _session(storage, "t")
    storage.context_watches.save(
        WatchRecord(target_id="t", config=WatchConfig(lead_id="l"))
    )

    reopened = Storage(path)
    assert [w.target_id for w in reopened.context_watches.load_all()] == ["t"]
    watch = reopened.get_session("t").context_watch  # type: ignore[union-attr]
    assert watch is not None and watch.lead_id == "l"


def test_save_replaces_and_delete_removes_the_row_and_its_summary(
    tmp_path: Path,
) -> None:
    storage = Storage(tmp_path / "w.db")
    _session(storage, "t")
    record = WatchRecord(target_id="t", config=WatchConfig(lead_id="l"))
    storage.context_watches.save(record)
    record.config.lead_id = "l2"
    storage.context_watches.save(record)
    assert len(storage.context_watches.load_all()) == 1
    assert storage.get_session("t").context_watch.lead_id == "l2"  # type: ignore[union-attr]

    storage.context_watches.delete("t")
    assert storage.get_session("t").context_watch is None  # type: ignore[union-attr]


def test_deleting_a_session_deletes_its_watch(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "w.db")
    _session(storage, "t")
    storage.context_watches.save(
        WatchRecord(target_id="t", config=WatchConfig(lead_id="l"))
    )
    listener = Listener(storage)

    delete_session(storage, "t")

    assert storage.context_watches.get("t") is None
    assert "t" not in storage.context_watches.summaries
    assert listener.calls == [("t", {"deleted": True})]


def test_an_unreadable_row_is_skipped_not_fatal(tmp_path: Path) -> None:
    path = tmp_path / "w.db"
    storage = Storage(path)
    storage.connection.execute(
        "INSERT INTO context_watches VALUES ('bad', '{}', 'nope', 'x', 'x')"
    )
    storage.connection.commit()
    assert Storage(path).context_watches.load_all() == []


def test_update_session_reports_the_fields_it_wrote(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "w.db")
    _session(storage, "t")
    listener = Listener(storage)

    storage.update_session("t", status=SessionStatus.RUNNING)
    storage.update_session(
        "t",
        context_usage=SessionContextUsage(
            used_tokens=1,
            context_window_tokens=2,
            updated_at=datetime.now(UTC),
            source="codex",
        ),
    )
    storage.update_session("t", focus=True)

    assert [(sid, sorted(w)) for sid, w in listener.calls] == [
        ("t", ["status", "updated_at"]),
        ("t", ["context_usage", "updated_at"]),
        ("t", ["focus", "updated_at"]),
    ]
    assert listener.calls[0][1]["status"] is SessionStatus.RUNNING


def test_restore_status_is_reported_like_any_status_write(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "w.db")
    _session(storage, "t")
    previous = storage.get_session("t")
    assert previous is not None
    storage.update_session("t", status=SessionStatus.RUNNING)
    listener = Listener(storage)

    storage.restore_status(previous)

    assert [sid for sid, _ in listener.calls] == ["t"]
    assert listener.calls[0][1]["status"] is SessionStatus.IDLE


def test_an_event_that_carries_a_status_is_reported(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "w.db")
    _session(storage, "t")
    listener = Listener(storage)

    storage.append_event(_event("t", status="running"))
    storage.append_event(_event("t"))
    storage.append_event(_event("t", status="waiting_input", awaiting_answer=True))
    storage.append_event_with_notifications(_event("t", status="idle"), [])

    assert listener.calls == [
        ("t", {"status": "running"}),
        ("t", {"status": "waiting_input", "awaiting_answer": True}),
        ("t", {"status": "idle"}),
    ]
    assert listener.methods == ["on_event"] * 3


def test_seeded_history_reports_its_last_status(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "w.db")
    _session(storage, "t")
    listener = Listener(storage)

    storage.seed_events("t", [_event("t"), _event("t", status="idle")])
    storage.seed_events("t", [_event("t")])

    assert listener.calls == [("t", {"status": "idle"})]


def _note(session_id: str, sequence: int, text: str, at: float) -> EventRecord:
    return EventRecord(
        session_id=session_id,
        ts=datetime.fromtimestamp(at, UTC),
        kind=EventKind.SYSTEM_NOTE,
        text=text,
        metadata={},
        sequence=sequence,
    )


def test_the_compaction_note_is_the_newest_one_after_the_given_time(
    tmp_path: Path,
) -> None:
    storage = Storage(tmp_path / "w.db")
    _session(storage, "t")
    store = storage.context_watches
    assert store.compaction_noted_at("t", "Context compacted", 0) is None
    storage.append_event(_note("t", 1, "Context compacted · 10 tokens", 100))
    storage.append_event(_note("t", 2, "Something else", 150))
    storage.append_event(_note("t", 3, "Context compacted · 20 tokens", 200))
    found = store.compaction_noted_at("t", "Context compacted", 120)
    assert found == datetime.fromtimestamp(200, UTC)
    assert store.compaction_noted_at("t", "Context compacted", 250) is None
    assert store.compaction_noted_at("t", "Session compacted", 0) is None
    assert store.compaction_noted_at("t", "Context compacted", 0) == found


def test_the_note_search_stops_at_the_newest_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = Storage(tmp_path / "w.db")
    _session(storage, "t")
    storage.append_event(_note("t", 1, "Context compacted", 100))
    for sequence in range(2, 6):
        storage.append_event(_note("t", sequence, "other", 100 + sequence))
    store = storage.context_watches
    assert store.compaction_noted_at("t", "Context compacted", 0) is not None
    monkeypatch.setattr("waypoint.context_watch.store.NOTE_SCAN_EVENTS", 3)
    assert store.compaction_noted_at("t", "Context compacted", 0) is None


def test_no_listener_costs_nothing_and_changes_nothing(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "w.db")
    _session(storage, "t")
    storage.update_session("t", status=SessionStatus.RUNNING)
    storage.append_event(_event("t", status="idle"))
    session = storage.get_session("t")
    assert session is not None and session.status is SessionStatus.IDLE


def test_a_failing_listener_does_not_fail_the_write(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "w.db")
    _session(storage, "t")

    FailingListener(storage)
    updated = storage.update_session("t", status=SessionStatus.RUNNING)
    assert updated.status is SessionStatus.RUNNING
    storage.append_event(_event("t", status="idle"))
    session = storage.get_session("t")
    assert session is not None and session.status is SessionStatus.IDLE


def test_the_listener_fires_on_the_writing_thread(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "w.db")
    _session(storage, "t")
    listener = ThreadListener(storage)
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(
            lambda: storage.update_session("t", status=SessionStatus.RUNNING)
        )
        worker.result()
    assert listener.threads and listener.threads[0] != threading.get_ident()
