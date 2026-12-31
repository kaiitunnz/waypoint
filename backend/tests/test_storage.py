import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from session_deletion import delete_session
from waypoint.fork_points import noted_compaction
from waypoint.schemas import (
    EventKind,
    EventRecord,
    LaunchMode,
    ScheduledSessionRecord,
    ScheduleStatus,
    SessionContextUsage,
    SessionRateLimitUsage,
    SessionRecord,
    SessionSource,
    SessionStatus,
    UsageWindow,
)
from waypoint.storage import _TODO_TRIGGER_SQL, Storage


def _make_session(storage: Storage, session_id: str, title: str) -> None:
    now = datetime.now(UTC)
    storage.create_session(
        SessionRecord(
            id=session_id,
            backend="codex",
            source=SessionSource.MANAGED,
            title=title,
            cwd="/tmp",
            status=SessionStatus.EXITED,
            created_at=now,
            updated_at=now,
            last_event_at=now,
            raw_log_path="/tmp/raw.log",
            structured_log_path="/tmp/events.jsonl",
        )
    )


def test_storage_round_trip(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    now = datetime.now(UTC)
    session = SessionRecord(
        id="session-1",
        backend="codex",
        source=SessionSource.MANAGED,
        title="Codex session",
        cwd="/tmp",
        launch_target_id="devbox",
        status=SessionStatus.STARTING,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/tmp/raw.log",
        structured_log_path="/tmp/events.jsonl",
        context_usage=SessionContextUsage(
            used_tokens=2048,
            context_window_tokens=8192,
            updated_at=now,
            source="codex",
            breakdown={"input_tokens": 1024, "output_tokens": 1024},
        ),
        rate_limit_usage=SessionRateLimitUsage(
            source="claude_code",
            updated_at=now,
            windows=[
                UsageWindow(
                    id="five_hour",
                    label="5h",
                    used_percent=42.0,
                    used_tokens=420,
                    remaining_tokens=580,
                    limit_tokens=1000,
                )
            ],
            notes=["CLI creds"],
        ),
    )
    storage.create_session(session)
    event = EventRecord(
        session_id="session-1",
        ts=now,
        kind=EventKind.USER_INPUT,
        text="hello",
        metadata={"status": SessionStatus.RUNNING},
        sequence=1,
    )
    persisted = storage.append_event(event)
    assert persisted.id is not None
    loaded = storage.get_session("session-1")
    assert loaded is not None
    assert loaded.cwd == "/tmp"
    assert loaded.launch_target_id == "devbox"
    assert loaded.status == SessionStatus.RUNNING
    assert loaded.context_usage is not None
    assert loaded.context_usage.used_tokens == 2048
    assert loaded.context_usage.context_window_tokens == 8192
    assert loaded.context_usage.breakdown == {
        "input_tokens": 1024,
        "output_tokens": 1024,
    }
    assert loaded.rate_limit_usage is not None
    assert loaded.rate_limit_usage.source == "claude_code"
    assert loaded.rate_limit_usage.windows[0].label == "5h"
    assert loaded.rate_limit_usage.windows[0].used_percent == 42.0
    assert loaded.rate_limit_usage.windows[0].remaining_tokens == 580
    events = storage.list_events("session-1")
    assert len(events) == 1


def test_storage_round_trips_tags(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    now = datetime.now(UTC)
    storage.create_session(
        SessionRecord(
            id="tagged",
            backend="codex",
            source=SessionSource.MANAGED,
            title="t",
            cwd="/tmp",
            status=SessionStatus.RUNNING,
            created_at=now,
            updated_at=now,
            last_event_at=now,
            raw_log_path="/tmp/raw.log",
            structured_log_path="/tmp/events.jsonl",
            tags={"role": "backend-lead", "overflow": ""},
        )
    )
    loaded = storage.get_session("tagged")
    assert loaded is not None
    # The JSON column decodes back to a dict, not the raw string.
    assert loaded.tags == {"role": "backend-lead", "overflow": ""}
    updated = storage.update_session("tagged", tags={"role": "qa"})
    assert updated.tags == {"role": "qa"}
    reloaded = storage.get_session("tagged")
    assert reloaded is not None
    assert reloaded.tags == {"role": "qa"}


def test_storage_defaults_tags_for_legacy_rows(tmp_path) -> None:
    """A row written before the tags column loads with empty tags, not a crash."""
    import sqlite3

    db = tmp_path / "waypoint.db"
    storage = Storage(db)
    _make_session(storage, "legacy", "legacy")
    storage.close()
    # Simulate a pre-migration row by nulling the column, then re-open (which
    # re-runs _ensure_column) and confirm the decode tolerates it.
    raw = sqlite3.connect(db)
    raw.execute("UPDATE sessions SET tags = '' WHERE id = 'legacy'")
    raw.commit()
    raw.close()
    reopened = Storage(db)
    loaded = reopened.get_session("legacy")
    assert loaded is not None
    assert loaded.tags == {}


def _insert_raw_preset(
    db,
    preset_id: str,
    spec_json: str,
    *,
    created: str = "2020-01-01T00:00:00+00:00",
    updated: str = "2020-01-02T00:00:00+00:00",
) -> None:
    import sqlite3

    raw = sqlite3.connect(db)
    raw.execute(
        "INSERT INTO session_presets "
        "(id, name, description, spec, is_default, created_at, updated_at) "
        "VALUES (?, ?, NULL, ?, 0, ?, ?)",
        (preset_id, preset_id, spec_json, created, updated),
    )
    raw.commit()
    raw.close()


def _raw_preset_row(db, preset_id: str):
    import sqlite3

    raw = sqlite3.connect(db)
    row = raw.execute(
        "SELECT spec, created_at, updated_at FROM session_presets WHERE id = ?",
        (preset_id,),
    ).fetchone()
    raw.close()
    return row


def test_preset_migration_strips_launch_target_id(tmp_path) -> None:
    """A legacy preset carrying launch_target_id has the key scrubbed on startup,
    keeping every other field and both timestamps untouched (ticket 1613)."""
    import json

    db = tmp_path / "waypoint.db"
    Storage(db).close()  # create the schema
    _insert_raw_preset(
        db,
        "legacy",
        json.dumps({"backend": "codex", "launch_target_id": "ssh-s0", "model": "m"}),
    )
    Storage(db).close()  # migration runs on open
    spec, created, updated = _raw_preset_row(db, "legacy")
    parsed = json.loads(spec)
    assert "launch_target_id" not in parsed
    assert parsed == {"backend": "codex", "model": "m"}
    assert (created, updated) == (
        "2020-01-01T00:00:00+00:00",
        "2020-01-02T00:00:00+00:00",
    )


def test_preset_migration_noop_without_key(tmp_path) -> None:
    import json

    db = tmp_path / "waypoint.db"
    Storage(db).close()
    _insert_raw_preset(db, "clean", json.dumps({"backend": "codex"}))
    Storage(db).close()
    spec, created, updated = _raw_preset_row(db, "clean")
    assert json.loads(spec) == {"backend": "codex"}
    assert (created, updated) == (
        "2020-01-01T00:00:00+00:00",
        "2020-01-02T00:00:00+00:00",
    )


def test_preset_migration_tolerates_malformed_and_non_object_json(tmp_path) -> None:
    """Malformed or non-object spec JSON is left as-is and never blocks startup."""
    db = tmp_path / "waypoint.db"
    Storage(db).close()
    _insert_raw_preset(db, "broken", "not json{")
    _insert_raw_preset(db, "array", "[1, 2, 3]")
    Storage(db).close()  # must not raise
    assert _raw_preset_row(db, "broken")[0] == "not json{"
    assert _raw_preset_row(db, "array")[0] == "[1, 2, 3]"


def test_preset_migration_is_idempotent(tmp_path) -> None:
    import json

    db = tmp_path / "waypoint.db"
    Storage(db).close()
    _insert_raw_preset(
        db, "legacy", json.dumps({"backend": "codex", "launch_target_id": "ssh-s0"})
    )
    Storage(db).close()  # first open strips
    Storage(db).close()  # second open finds no key, writes nothing
    spec, created, updated = _raw_preset_row(db, "legacy")
    assert json.loads(spec) == {"backend": "codex"}
    assert (created, updated) == (
        "2020-01-01T00:00:00+00:00",
        "2020-01-02T00:00:00+00:00",
    )


def test_storage_round_trips_pinned_at(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    now = datetime.now(UTC)
    session = SessionRecord(
        id="session-pin",
        backend="codex",
        source=SessionSource.MANAGED,
        title="Codex session",
        cwd="/tmp",
        status=SessionStatus.RUNNING,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/tmp/raw.log",
        structured_log_path="/tmp/events.jsonl",
    )
    storage.create_session(session)

    loaded = storage.get_session("session-pin")
    assert loaded is not None
    assert loaded.pinned_at is None

    pinned = storage.update_session("session-pin", pinned_at=now)
    assert pinned.pinned_at == now

    unpinned = storage.update_session("session-pin", pinned_at=None)
    assert unpinned.pinned_at is None


def test_session_round_trip_persists_launch_mode(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    now = datetime.now(UTC)
    session = SessionRecord(
        id="session-lm",
        backend="codex",
        source=SessionSource.MANAGED,
        title="Codex via tmux",
        cwd="/tmp",
        launch_mode=LaunchMode.TMUX_WRAPPER,
        status=SessionStatus.RUNNING,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/tmp/raw.log",
        structured_log_path="/tmp/events.jsonl",
    )
    storage.create_session(session)

    loaded = storage.get_session("session-lm")
    assert loaded is not None
    assert loaded.launch_mode == LaunchMode.TMUX_WRAPPER


def test_session_round_trip_persists_spawner_session_id(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    now = datetime.now(UTC)
    session = SessionRecord(
        id="child-1",
        backend="claude_code",
        source=SessionSource.MANAGED,
        title="Child",
        cwd="/tmp",
        status=SessionStatus.IDLE,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/tmp/raw.log",
        structured_log_path="/tmp/events.jsonl",
        spawner_session_id="parent-1",
    )
    storage.create_session(session)

    loaded = storage.get_session("child-1")
    assert loaded is not None
    assert loaded.spawner_session_id == "parent-1"

    updated = storage.update_session("child-1", spawner_session_id="parent-2")
    assert updated.spawner_session_id == "parent-2"


def test_session_round_trip_persists_resolved_model(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    now = datetime.now(UTC)
    session = SessionRecord(
        id="session-resolved-model",
        backend="claude_code",
        source=SessionSource.MANAGED,
        title="Claude session",
        cwd="/tmp",
        status=SessionStatus.RUNNING,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/tmp/raw.log",
        structured_log_path="/tmp/events.jsonl",
        model="sonnet",
    )
    storage.create_session(session)

    loaded = storage.get_session("session-resolved-model")
    assert loaded is not None
    assert loaded.model == "sonnet"
    assert loaded.resolved_model is None

    updated = storage.update_session(
        "session-resolved-model", resolved_model="claude-sonnet-5"
    )
    assert updated.resolved_model == "claude-sonnet-5"
    # The user's selection is untouched by the resolved-model update.
    assert updated.model == "sonnet"

    reloaded = storage.get_session("session-resolved-model")
    assert reloaded is not None
    assert reloaded.resolved_model == "claude-sonnet-5"


def test_schedule_round_trip_persists_launch_mode(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    now = datetime.now(UTC)
    schedule = ScheduledSessionRecord(
        id="schedule-1",
        backend="codex",
        cwd="/tmp/project",
        launch_mode=LaunchMode.TMUX_WRAPPER,
        title="Nightly run",
        args=["--dangerously-skip-permissions"],
        config_overrides=["model_reasoning_effort=high"],
        initial_prompt="Ship it",
        permission_mode="full_access",
        model="gpt-4.1",
        effort="high",
        scheduled_at=now + timedelta(minutes=15),
        created_at=now,
        status=ScheduleStatus.PENDING,
    )
    storage.create_schedule(schedule)

    loaded = storage.get_schedule(schedule.id)
    assert loaded is not None
    assert loaded.launch_mode == LaunchMode.TMUX_WRAPPER
    assert loaded.args == ["--dangerously-skip-permissions"]
    assert loaded.config_overrides == ["model_reasoning_effort=high"]
    assert storage.list_schedules()[0].launch_mode == LaunchMode.TMUX_WRAPPER


def test_schedule_recurrence_fields_round_trip(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    now = datetime.now(UTC)
    occurrence = now - timedelta(minutes=1)
    schedule = ScheduledSessionRecord(
        id="rec-1",
        backend="codex",
        cwd="/tmp/project",
        cron="0 9 * * 1-5",
        timezone="America/New_York",
        last_run_at=occurrence,
        last_run_status="launched",
        last_failure_reason="prior boom",
        scheduled_at=now + timedelta(minutes=15),
        created_at=now,
        status=ScheduleStatus.PENDING,
    )
    storage.create_schedule(schedule)
    loaded = storage.get_schedule("rec-1")
    assert loaded is not None
    assert loaded.cron == "0 9 * * 1-5"
    assert loaded.timezone == "America/New_York"
    assert loaded.last_run_at == occurrence
    assert loaded.last_run_status == "launched"
    assert loaded.last_failure_reason == "prior boom"


def test_claim_recurring_schedule_is_conditional(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    now = datetime.now(UTC)
    due = now - timedelta(seconds=1)
    nxt = now + timedelta(minutes=1)
    storage.create_schedule(
        ScheduledSessionRecord(
            id="rec-2",
            backend="codex",
            cwd="/tmp/project",
            cron="* * * * *",
            timezone="UTC",
            scheduled_at=due,
            created_at=now,
            status=ScheduleStatus.PENDING,
        )
    )
    claimed = storage.claim_recurring_schedule("rec-2", due, nxt)
    assert claimed is not None
    assert claimed.scheduled_at == nxt
    # A second claim at the stale due time no longer matches → None.
    assert storage.claim_recurring_schedule("rec-2", due, nxt) is None
    # A cancelled row is never claimed.
    storage.update_schedule("rec-2", status=ScheduleStatus.CANCELLED)
    assert storage.claim_recurring_schedule("rec-2", nxt, now) is None


def test_recurrence_columns_added_to_legacy_tables(tmp_path) -> None:
    import sqlite3

    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    # Pre-recurrence schema (no cron/timezone/last_run_* columns).
    conn.executescript("""
        CREATE TABLE scheduled_sessions (
            id TEXT PRIMARY KEY,
            backend TEXT NOT NULL,
            cwd TEXT NOT NULL,
            scheduled_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
        );
        CREATE TABLE scheduled_messages (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            text TEXT NOT NULL DEFAULT '',
            scheduled_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
        );
        """)
    conn.commit()
    conn.close()

    Storage(db_path)  # additive migration must not raise

    check = sqlite3.connect(db_path)
    for table in ("scheduled_sessions", "scheduled_messages"):
        cols = {
            row[1] for row in check.execute(f"PRAGMA table_info({table})").fetchall()
        }
        assert {
            "cron",
            "timezone",
            "last_run_at",
            "last_run_status",
            "last_failure_reason",
        } <= cols
    check.close()


def _seed_session(
    tmp_path,
    *,
    session_id: str = "sess",
) -> tuple[Storage, datetime]:
    storage = Storage(tmp_path / "waypoint.db")
    now = datetime.now(UTC)
    storage.create_session(
        SessionRecord(
            id=session_id,
            backend="codex",
            source=SessionSource.MANAGED,
            title="seeded",
            cwd="/tmp",
            status=SessionStatus.RUNNING,
            created_at=now,
            updated_at=now,
            last_event_at=now,
            raw_log_path="/tmp/raw.log",
            structured_log_path="/tmp/events.jsonl",
        )
    )
    return storage, now


def _append(
    storage: Storage,
    session_id: str,
    *,
    sequence: int,
    kind: EventKind,
    text: str,
    ts: datetime,
    item_id: str | None = None,
    metadata: dict[str, object] | None = None,
) -> None:
    metadata = dict(metadata or {})
    if item_id is not None:
        metadata["item_id"] = item_id
    storage.append_event(
        EventRecord(
            session_id=session_id,
            ts=ts,
            kind=kind,
            text=text,
            metadata=metadata,
            sequence=sequence,
        )
    )


def test_list_events_returns_full_history_in_ascending_order(tmp_path) -> None:
    storage, now = _seed_session(tmp_path)
    for i in range(5):
        _append(
            storage,
            "sess",
            sequence=i + 1,
            kind=EventKind.AGENT_OUTPUT,
            text=f"chunk-{i}",
            ts=now + timedelta(seconds=i),
        )
    assert [event.sequence for event in storage.list_events("sess")] == [1, 2, 3, 4, 5]


def test_seed_events_assigns_sequences_and_stamps_version(tmp_path) -> None:
    storage, now = _seed_session(tmp_path)
    seeded = storage.seed_events(
        "sess",
        [
            EventRecord(
                session_id="sess",
                ts=now,
                kind=EventKind.USER_INPUT,
                text="hello",
                metadata={},
                sequence=0,  # ignored; reassigned from MAX(sequence)+1
            ),
            EventRecord(
                session_id="sess",
                ts=now + timedelta(seconds=1),
                kind=EventKind.AGENT_OUTPUT,
                text="hi there",
                metadata={"item_id": "a1"},
                sequence=0,
            ),
        ],
    )
    assert [e.sequence for e in seeded] == [1, 2]
    assert all(e.metadata["version"] == 1 for e in seeded)
    stored = storage.list_events("sess")
    assert [e.kind for e in stored] == [EventKind.USER_INPUT, EventKind.AGENT_OUTPUT]
    assert [e.text for e in stored] == ["hello", "hi there"]


def test_seed_events_appends_after_existing_events(tmp_path) -> None:
    storage, now = _seed_session(tmp_path)
    _append(
        storage,
        "sess",
        sequence=1,
        kind=EventKind.SYSTEM_NOTE,
        text="existing",
        ts=now,
    )
    storage.seed_events(
        "sess",
        [
            EventRecord(
                session_id="sess",
                ts=now + timedelta(seconds=1),
                kind=EventKind.USER_INPUT,
                text="imported",
                metadata={},
                sequence=99,
            )
        ],
    )
    assert [e.sequence for e in storage.list_events("sess")] == [1, 2]


def test_seed_events_empty_is_noop(tmp_path) -> None:
    storage, _ = _seed_session(tmp_path)
    assert storage.seed_events("sess", []) == []
    assert storage.list_events("sess") == []


def test_list_events_with_cursor_returns_only_newer_rows(tmp_path) -> None:
    # Cursor-after semantics is the legacy reconnect/catch-up path: return
    # everything strictly newer than the supplied id, no clamp.
    storage, now = _seed_session(tmp_path)
    for i in range(6):
        _append(
            storage,
            "sess",
            sequence=i + 1,
            kind=EventKind.AGENT_OUTPUT,
            text=f"chunk-{i}",
            ts=now + timedelta(seconds=i),
        )
    rows = storage.list_events("sess")
    second_id = rows[1].id
    assert second_id is not None
    catchup = storage.list_events("sess", cursor=second_id)
    assert [event.sequence for event in catchup] == [3, 4, 5, 6]


def test_list_events_by_message_count_groups_agent_deltas_by_item_id(
    tmp_path,
) -> None:
    # A single Codex agent reply streams as many same-item_id deltas. The
    # paginator must treat the run as one logical message so a tail of 1
    # reliably captures the entire reply.
    storage, now = _seed_session(tmp_path)
    for i in range(20):
        _append(
            storage,
            "sess",
            sequence=i + 1,
            kind=EventKind.AGENT_OUTPUT,
            text=f"d{i}",
            ts=now + timedelta(seconds=i),
            item_id="msg-A",
        )
    page = storage.list_events_by_message_count("sess", message_limit=1)
    assert [event.sequence for event in page] == list(range(1, 21))


def test_list_events_by_message_count_pairs_tool_call_with_results(tmp_path) -> None:
    # tool_call + tool_result events sharing item_id render as one tool
    # pair (frontend buildTranscriptItems), so they share a key and count
    # as one logical message.
    storage, now = _seed_session(tmp_path)
    _append(
        storage,
        "sess",
        sequence=1,
        kind=EventKind.TOOL_CALL,
        text="ls",
        ts=now,
        item_id="call-A",
    )
    for i in range(3):
        _append(
            storage,
            "sess",
            sequence=2 + i,
            kind=EventKind.TOOL_RESULT,
            text=f"out{i}",
            ts=now + timedelta(seconds=i + 1),
            item_id="call-A",
        )
    page = storage.list_events_by_message_count("sess", message_limit=1)
    assert [event.sequence for event in page] == [1, 2, 3, 4]


def test_list_events_by_message_count_only_anchors_consume_budget(
    tmp_path,
) -> None:
    # Only anchor kinds (user/agent/tool/approval) consume the page budget;
    # bookkeeping system_notes ride along free so the count tracks visible
    # bubbles, not raw chattiness.
    storage, now = _seed_session(tmp_path)
    _append(
        storage,
        "sess",
        sequence=1,
        kind=EventKind.USER_INPUT,
        text="hi",
        ts=now,
    )
    # Codex-style bookkeeping noise around the agent reply.
    _append(
        storage,
        "sess",
        sequence=2,
        kind=EventKind.SYSTEM_NOTE,
        text="Started reasoning",
        ts=now + timedelta(seconds=1),
    )
    for i in range(3):
        _append(
            storage,
            "sess",
            sequence=3 + i,
            kind=EventKind.AGENT_OUTPUT,
            text=f"d{i}",
            ts=now + timedelta(seconds=i + 2),
            item_id="msg-A",
        )
    _append(
        storage,
        "sess",
        sequence=6,
        kind=EventKind.SYSTEM_NOTE,
        text="Turn completed",
        ts=now + timedelta(seconds=6),
    )
    # 2 anchors = user_input + agent run. Both system_notes ride along.
    page = storage.list_events_by_message_count("sess", message_limit=2)
    assert [event.sequence for event in page] == [1, 2, 3, 4, 5, 6]
    # 1 anchor = just the agent run. Both system_notes ride along (the
    # backward walk doesn't break on non-anchors so the leading
    # "Started reasoning" stays attached to the agent run); user_input
    # falls off the page.
    page = storage.list_events_by_message_count("sess", message_limit=1)
    assert [event.sequence for event in page] == [2, 3, 4, 5, 6]


def test_list_events_by_message_count_dedupes_non_contiguous_anchor_keys(
    tmp_path,
) -> None:
    # Codex interleaves events for concurrent tool calls, so the same
    # item_id can appear as multiple non-contiguous runs in sequence
    # order. The frontend coalesces them into one bubble (mergeEvents
    # matches by item_id regardless of position), so the paginator must
    # too — otherwise an N-message page comes up short of N visible
    # bubbles.
    storage, now = _seed_session(tmp_path)
    # Tool A starts, B starts and finishes, A finishes — A's events end
    # up split across sequences 1 and 4-5.
    _append(
        storage,
        "sess",
        sequence=1,
        kind=EventKind.TOOL_CALL,
        text="ls",
        ts=now,
        item_id="call-A",
    )
    _append(
        storage,
        "sess",
        sequence=2,
        kind=EventKind.TOOL_CALL,
        text="cat",
        ts=now + timedelta(seconds=1),
        item_id="call-B",
    )
    _append(
        storage,
        "sess",
        sequence=3,
        kind=EventKind.TOOL_RESULT,
        text="hello",
        ts=now + timedelta(seconds=2),
        item_id="call-B",
    )
    _append(
        storage,
        "sess",
        sequence=4,
        kind=EventKind.TOOL_RESULT,
        text="out",
        ts=now + timedelta(seconds=3),
        item_id="call-A",
    )
    _append(
        storage,
        "sess",
        sequence=5,
        kind=EventKind.TOOL_RESULT,
        text="done",
        ts=now + timedelta(seconds=4),
        item_id="call-A",
    )
    # 2 visible bubbles total (tool A, tool B). A page of 2 should
    # surface every event, even though A appears as two contiguous runs.
    page = storage.list_events_by_message_count("sess", message_limit=2)
    assert [event.sequence for event in page] == [1, 2, 3, 4, 5]


def test_list_events_by_message_count_before_sequence_returns_older_window(
    tmp_path,
) -> None:
    # Mirrors a "Load older" call: paginate strictly before a cursor.
    storage, now = _seed_session(tmp_path)
    for i in range(6):
        _append(
            storage,
            "sess",
            sequence=i + 1,
            kind=EventKind.USER_INPUT,
            text=f"u{i}",
            ts=now + timedelta(seconds=i),
        )
    page = storage.list_events_by_message_count(
        "sess", message_limit=2, before_sequence=5
    )
    # sequences < 5 → 1..4; latest 2 messages (each user_input is its own
    # message) → 3, 4 in ascending order.
    assert [event.sequence for event in page] == [3, 4]


def test_list_events_by_message_count_caps_anchorless_pages(tmp_path) -> None:
    # Sessions with no anchor events at all (tmux raw_terminal_chunk
    # streams, system_note-only history after a cold restart) would
    # otherwise pull the entire transcript per page since nothing
    # increments the message counter. The hard event cap keeps payload
    # bounded and surfaces ``has_more`` so the caller can paginate.
    storage, now = _seed_session(tmp_path)
    for i in range(2500):
        _append(
            storage,
            "sess",
            sequence=i + 1,
            kind=EventKind.SYSTEM_NOTE,
            text=f"note-{i}",
            ts=now + timedelta(seconds=i),
        )
    page = storage.list_events_by_message_count("sess", message_limit=20)
    assert len(page) == 2000  # _MAX_EVENTS_PER_PAGE
    # Cap was hit walking DESC from sequence 2500; the page covers the
    # 2000 newest events (501..2500 in ASC order).
    assert page[0].sequence == 501
    assert page[-1].sequence == 2500
    assert storage.has_events_before_sequence("sess", page[0].sequence) is True


def test_list_events_by_message_count_does_not_truncate_a_single_anchor(
    tmp_path,
) -> None:
    # The event cap is a safety net for anchorless walks; a real
    # logical message must come through whole even if it has more raw
    # events than the cap. Otherwise the chat view paints a chopped-off
    # Codex reply (2500-delta agent_output) and the user has to "Load
    # older" to reassemble one bubble — which contradicts the
    # paginator's contract.
    storage, now = _seed_session(tmp_path)
    for i in range(2500):
        _append(
            storage,
            "sess",
            sequence=i + 1,
            kind=EventKind.AGENT_OUTPUT,
            text=f"d{i}",
            ts=now + timedelta(seconds=i),
            item_id="msg-A",
        )
    page = storage.list_events_by_message_count("sess", message_limit=1)
    # All 2500 events belong to the single anchor and must arrive
    # together, even though that exceeds _MAX_EVENTS_PER_PAGE.
    assert len(page) == 2500
    assert page[0].sequence == 1
    assert page[-1].sequence == 2500


def test_list_events_by_message_count_caps_at_anchor_boundary(tmp_path) -> None:
    # When pages span multiple anchors and the cumulative event count
    # crosses the cap, stop at the next *anchor boundary* rather than
    # in the middle of a message.
    storage, now = _seed_session(tmp_path)
    seq = 0
    # 1500-event anchor A (newer), then 1500-event anchor B (older).
    for i in range(1500):
        seq += 1
        _append(
            storage,
            "sess",
            sequence=seq,
            kind=EventKind.AGENT_OUTPUT,
            text=f"b{i}",
            ts=now + timedelta(seconds=seq),
            item_id="msg-B",
        )
    for i in range(1500):
        seq += 1
        _append(
            storage,
            "sess",
            sequence=seq,
            kind=EventKind.AGENT_OUTPUT,
            text=f"a{i}",
            ts=now + timedelta(seconds=seq),
            item_id="msg-A",
        )
    page = storage.list_events_by_message_count("sess", message_limit=10)
    # A fits whole (1500 events). The walk would cross into B at event
    # 1501, but cap (>= 2000) hasn't been reached yet, so B starts
    # collecting too. After all 1500 of B's events the cap is at 3000
    # > 2000, but we already finished B before the next anchor — page
    # contains everything (3000 events) and has_more=False.
    assert len(page) == 3000


def test_list_events_by_message_count_caps_before_third_anchor(tmp_path) -> None:
    # With three large anchors, the cap kicks in at the boundary into
    # the third (cumulative > 2000), keeping the first two whole.
    storage, now = _seed_session(tmp_path)
    seq = 0
    for label in ("c", "b", "a"):  # oldest to newest, so DESC order is a, b, c
        for i in range(1500):
            seq += 1
            _append(
                storage,
                "sess",
                sequence=seq,
                kind=EventKind.AGENT_OUTPUT,
                text=f"{label}{i}",
                ts=now + timedelta(seconds=seq),
                item_id=f"msg-{label.upper()}",
            )
    page = storage.list_events_by_message_count("sess", message_limit=10)
    # DESC walk: A whole (1500), B starts (cap not yet hit), B whole
    # (cumulative 3000 >= 2000). Trying to cross into C: cap check
    # fires, break before adding any C events.
    assert len(page) == 3000
    assert page[0].text == "b0"  # oldest in page
    assert page[-1].text == "a1499"  # newest in page


def test_has_events_before_sequence(tmp_path) -> None:
    storage, now = _seed_session(tmp_path)
    for i in range(3):
        _append(
            storage,
            "sess",
            sequence=i + 1,
            kind=EventKind.AGENT_OUTPUT,
            text=f"d{i}",
            ts=now + timedelta(seconds=i),
        )
    assert storage.has_events_before_sequence("sess", 1) is False
    assert storage.has_events_before_sequence("sess", 2) is True
    assert storage.has_events_before_sequence("sess", 99) is True


def test_latest_todo_event_returns_highest_sequence_todo(tmp_path) -> None:
    storage, now = _seed_session(tmp_path)
    _append(
        storage,
        "sess",
        sequence=1,
        kind=EventKind.TOOL_RESULT,
        text="old todos",
        ts=now,
        metadata={"item_type": "todo_list"},
    )
    _append(
        storage,
        "sess",
        sequence=2,
        kind=EventKind.TOOL_RESULT,
        text="newer todos",
        ts=now + timedelta(seconds=1),
        metadata={"tool_name": "TodoWrite"},
    )
    # A later non-todo event must not shadow the latest todo snapshot.
    _append(
        storage,
        "sess",
        sequence=3,
        kind=EventKind.AGENT_OUTPUT,
        text="reply",
        ts=now + timedelta(seconds=2),
    )
    latest = storage.latest_todo_event("sess")
    assert latest is not None
    assert latest.sequence == 2


def test_latest_todo_event_matches_default_api_tool_name(tmp_path) -> None:
    storage, now = _seed_session(tmp_path)
    _append(
        storage,
        "sess",
        sequence=1,
        kind=EventKind.TOOL_RESULT,
        text="todos",
        ts=now,
        metadata={"tool_name": "default_api:todowrite"},
    )
    latest = storage.latest_todo_event("sess")
    assert latest is not None
    assert latest.sequence == 1


def test_latest_todo_event_returns_none_without_todos(tmp_path) -> None:
    storage, now = _seed_session(tmp_path)
    for i in range(3):
        _append(
            storage,
            "sess",
            sequence=i + 1,
            kind=EventKind.AGENT_OUTPUT,
            text=f"d{i}",
            ts=now + timedelta(seconds=i),
            metadata={"tool_name": "Bash"},
        )
    assert storage.latest_todo_event("sess") is None


def test_latest_todo_event_follows_the_newest_task_event(tmp_path) -> None:
    storage, now = _seed_session(tmp_path)
    assert storage.latest_todo_event("sess") is None
    assert storage.sessions_without_todo_pointer() == []

    for sequence, text in enumerate(("one", "two"), start=1):
        _append(
            storage,
            "sess",
            sequence=sequence,
            kind=EventKind.TOOL_RESULT,
            text=text,
            ts=now,
            metadata={"item_type": "todo_list"},
        )
        latest = storage.latest_todo_event("sess")
        assert latest is not None and latest.text == text

    # A server from before the pointer inserts the rows alone.
    storage.connection.execute(
        "INSERT INTO events (session_id, ts, kind, text, metadata, sequence) "
        "VALUES ('sess', ?, 'tool_call', 'three', ?, 3)",
        (now.isoformat(), '{"tool_name": "default_api:TodoWrite"}'),
    )
    storage.connection.commit()
    latest = storage.latest_todo_event("sess")
    assert latest is not None and latest.text == "three"

    _make_session(storage, "clone", "clone")
    assert storage.latest_todo_event("clone") is None
    storage.clone_events("sess", "clone")
    cloned = storage.latest_todo_event("clone")
    assert cloned is not None and cloned.text == "three"


@pytest.mark.parametrize(
    ("metadata", "expected"), [({}, None), ({"tool_name": "TodoWrite"}, "list")]
)
def test_latest_todo_event_searches_a_session_once(
    tmp_path, metadata: dict[str, object], expected: str | None
) -> None:
    storage, now = _seed_session(tmp_path)
    _append(
        storage,
        "sess",
        sequence=1,
        kind=EventKind.TOOL_CALL,
        text="list",
        ts=now,
        metadata=metadata,
    )
    # As a database from before the pointer column.
    storage.connection.execute("UPDATE sessions SET latest_todo_event_id = NULL")
    storage.connection.commit()
    assert storage.sessions_without_todo_pointer() == ["sess"]

    found = storage.latest_todo_event("sess")

    assert (found.text if found else None) == expected
    assert storage.sessions_without_todo_pointer() == []
    statements: list[str] = []
    storage.connection.set_trace_callback(statements.append)
    assert storage.latest_todo_event("sess") == found
    storage.connection.set_trace_callback(None)
    assert not any("json_extract" in statement for statement in statements)


def _todo_trigger_sql(storage: Storage) -> str:
    row = storage.connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'trigger' "
        "AND name = 'events_latest_todo'"
    ).fetchone()
    return " ".join(row["sql"].split())


def test_todo_trigger_is_kept_when_its_predicate_has_not_changed(tmp_path) -> None:
    storage, now = _seed_session(tmp_path)
    _append(
        storage,
        "sess",
        sequence=1,
        kind=EventKind.TOOL_RESULT,
        text="list",
        ts=now,
        metadata={"item_type": "todo_list"},
    )
    pointer = storage.connection.execute(
        "SELECT latest_todo_event_id FROM sessions"
    ).fetchone()[0]
    assert pointer
    trigger = _todo_trigger_sql(storage)
    storage.connection.close()

    reopened = Storage(tmp_path / "waypoint.db")

    assert _todo_trigger_sql(reopened) == trigger
    assert (
        reopened.connection.execute(
            "SELECT latest_todo_event_id FROM sessions"
        ).fetchone()[0]
        == pointer
    )


def test_todo_trigger_with_another_predicate_is_replaced(tmp_path) -> None:
    storage, now = _seed_session(tmp_path)
    current = _todo_trigger_sql(storage)
    # A server that recognised only the task-list item type.
    storage.connection.executescript("""
        DROP TRIGGER events_latest_todo;
        CREATE TRIGGER events_latest_todo AFTER INSERT ON events
        WHEN json_extract(NEW.metadata, '$.item_type') = 'todo_list'
        BEGIN
            UPDATE sessions SET latest_todo_event_id = NEW.id
            WHERE id = NEW.session_id;
        END;
        """)
    _append(
        storage,
        "sess",
        sequence=1,
        kind=EventKind.TOOL_CALL,
        text="list",
        ts=now,
        metadata={"tool_name": "TodoWrite"},
    )
    storage.connection.execute("UPDATE sessions SET latest_todo_event_id = 0")
    storage.connection.commit()
    storage.connection.close()

    reopened = Storage(tmp_path / "waypoint.db")

    assert _todo_trigger_sql(reopened) == current
    assert reopened.sessions_without_todo_pointer() == ["sess"]
    found = reopened.latest_todo_event("sess")
    assert found is not None and found.text == "list"
    _append(
        reopened,
        "sess",
        sequence=2,
        kind=EventKind.TOOL_CALL,
        text="newer",
        ts=now,
        metadata={"tool_name": "TodoWrite"},
    )
    latest = reopened.latest_todo_event("sess")
    assert latest is not None and latest.text == "newer"


def test_a_second_process_opening_a_database_without_the_trigger_does_not_clash(
    tmp_path,
) -> None:
    storage, _ = _seed_session(tmp_path)
    storage.connection.execute("DROP TRIGGER events_latest_todo")
    storage.connection.commit()
    # Another process holds the write lock, as it creates the trigger.
    rival = sqlite3.connect(tmp_path / "waypoint.db", isolation_level=None)
    rival.execute("BEGIN IMMEDIATE")
    errors: list[Exception] = []

    def open_beside_it() -> None:
        try:
            storage._ensure_todo_trigger()
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=open_beside_it)
    thread.start()
    thread.join(0.3)
    assert thread.is_alive()
    rival.execute(_TODO_TRIGGER_SQL)
    rival.execute("COMMIT")
    thread.join(10)

    assert errors == []
    assert _todo_trigger_sql(storage)
    rival.close()


def test_latest_todo_event_is_searched_for_when_its_event_is_gone(tmp_path) -> None:
    storage, now = _seed_session(tmp_path)
    for sequence, text in enumerate(("old", "new"), start=1):
        _append(
            storage,
            "sess",
            sequence=sequence,
            kind=EventKind.TOOL_RESULT,
            text=text,
            ts=now,
            metadata={"item_type": "todo_list"},
        )
    latest = storage.latest_todo_event("sess")
    assert latest is not None and latest.text == "new"
    # As after trimming the session's events.
    storage.connection.execute("DELETE FROM events WHERE id = ?", (latest.id,))
    storage.connection.commit()

    found = storage.latest_todo_event("sess")

    assert found is not None and found.text == "old"
    pointer = storage.connection.execute(
        "SELECT latest_todo_event_id FROM sessions"
    ).fetchone()[0]
    assert pointer == found.id
    storage.connection.execute("DELETE FROM events")
    storage.connection.commit()
    assert storage.latest_todo_event("sess") is None
    assert storage.sessions_without_todo_pointer() == []


def test_a_session_write_listener_is_added_once_and_removed_cleanly(tmp_path) -> None:
    storage, _ = _seed_session(tmp_path)
    heard: list[str] = []

    class Listener:
        def on_write(self, session_id: str, written) -> None:
            heard.append(session_id)

        def on_event(self, session_id: str, metadata) -> None:
            heard.append(session_id)

    listener = Listener()
    storage.add_session_write_listener(listener)
    storage.add_session_write_listener(listener)
    storage.update_session("sess", title="one")
    assert heard == ["sess"]

    storage.remove_session_write_listener(listener)
    storage.remove_session_write_listener(listener)
    storage.update_session("sess", title="two")
    assert heard == ["sess"]


def test_a_session_write_listener_that_fails_does_not_stop_the_next(tmp_path) -> None:
    storage, _ = _seed_session(tmp_path)
    heard: list[str] = []

    class Failing:
        def on_write(self, session_id: str, written) -> None:
            raise RuntimeError("bug")

        def on_event(self, session_id: str, metadata) -> None:
            raise RuntimeError("bug")

    class Listening:
        def on_write(self, session_id: str, written) -> None:
            heard.append("write")

        def on_event(self, session_id: str, metadata) -> None:
            heard.append("event")

    storage.add_session_write_listener(Failing())
    storage.add_session_write_listener(Listening())

    updated = storage.update_session("sess", title="one")
    storage.append_event(
        EventRecord(
            session_id="sess",
            ts=datetime.now(UTC),
            kind=EventKind.SYSTEM_NOTE,
            text="idle",
            metadata={"status": "idle"},
            sequence=1,
        )
    )

    assert updated.title == "one"
    assert heard == ["write", "event"]


def test_storage_serializes_concurrent_threads(tmp_path) -> None:
    # Regression: FastAPI dispatches sync deps onto a threadpool, so the auth
    # path could call ``get_token_expiry`` on the shared connection from many
    # threads simultaneously and trip
    # ``sqlite3.InterfaceError: bad parameter or other API misuse``.
    storage = Storage(tmp_path / "waypoint.db")
    now = datetime.now(UTC)
    expires = now + timedelta(days=30)
    tokens = [f"tok-{i:03d}" for i in range(32)]
    for token in tokens:
        storage.insert_token(token, expires)

    def hammer(token: str) -> datetime | None:
        for _ in range(64):
            storage.get_token_expiry(token)
            storage.refresh_token_expiry(token, expires)
        return storage.get_token_expiry(token)

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(hammer, tokens))

    assert all(result is not None for result in results)


def test_transport_state_round_trip(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    now = datetime.now(UTC)
    session = SessionRecord(
        id="session-state",
        backend="codex",
        source=SessionSource.MANAGED,
        title="Codex session",
        cwd="/tmp",
        status=SessionStatus.RUNNING,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/tmp/raw.log",
        structured_log_path="/tmp/events.jsonl",
        transport_state={"thread_id": "tid-42", "extra": {"nested": True}},
    )
    storage.create_session(session)
    loaded = storage.get_session("session-state")
    assert loaded is not None
    assert loaded.transport_state == {"thread_id": "tid-42", "extra": {"nested": True}}

    updated = storage.update_session(
        "session-state", transport_state={"thread_id": "tid-43"}
    )
    assert updated.transport_state == {"thread_id": "tid-43"}


def test_session_with_empty_transport_state_round_trips_as_empty(tmp_path) -> None:
    """A row whose ``transport_state`` is an explicit empty JSON object
    must load as an empty dict (no implicit reconstruction from
    sibling columns now that the per-plugin typed columns are gone)."""
    storage = Storage(tmp_path / "waypoint.db")
    now = datetime.now(UTC)
    session = SessionRecord(
        id="session-empty",
        backend="codex",
        source=SessionSource.MANAGED,
        title="Codex session",
        cwd="/tmp",
        status=SessionStatus.RUNNING,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/tmp/raw.log",
        structured_log_path="/tmp/events.jsonl",
    )
    storage.create_session(session)
    storage.connection.execute(
        "UPDATE sessions SET transport_state = '{}' WHERE id = ?",
        ("session-empty",),
    )
    storage.connection.commit()
    loaded = storage.get_session("session-empty")
    assert loaded is not None
    assert loaded.transport_state == {}


def test_append_event_stamps_envelope_version(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    now = datetime.now(UTC)
    session = SessionRecord(
        id="session-evt",
        backend="codex",
        source=SessionSource.MANAGED,
        title="Codex session",
        cwd="/tmp",
        status=SessionStatus.RUNNING,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/tmp/raw.log",
        structured_log_path="/tmp/events.jsonl",
    )
    storage.create_session(session)
    persisted = storage.append_event(
        EventRecord(
            session_id="session-evt",
            ts=now,
            kind=EventKind.AGENT_OUTPUT,
            text="hello",
            metadata={"item_id": "msg-1"},
            sequence=1,
        )
    )
    assert persisted.metadata["version"] == 1
    assert persisted.metadata["item_id"] == "msg-1"

    explicit = storage.append_event(
        EventRecord(
            session_id="session-evt",
            ts=now,
            kind=EventKind.AGENT_OUTPUT,
            text="world",
            metadata={"version": 2, "item_id": "msg-2"},
            sequence=2,
        )
    )
    # Existing version isn't clobbered — replay paths can opt into a
    # newer schema without storage rewriting them.
    assert explicit.metadata["version"] == 2


def test_board_append_log_is_ordered_and_keyless(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    first = storage.add_board_entry("topic:plan", "hello", author_session_id="s1")
    second = storage.add_board_entry("topic:plan", "world", author_session_id="s2")
    assert first.key is None
    assert second.id > first.id
    entries = storage.list_board_entries("topic:plan")
    assert [e.text for e in entries] == ["hello", "world"]
    assert [e.author_session_id for e in entries] == ["s1", "s2"]


def test_board_keyed_entry_upserts_in_place(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    created = storage.add_board_entry(
        "team:p1", "draft", key="status", metadata={"v": 1}
    )
    updated = storage.add_board_entry(
        "team:p1", "final", key="status", metadata={"v": 2}
    )
    # Same cell, stable id, latest value wins.
    assert updated.id == created.id
    rows = storage.list_board_entries("team:p1", key="status")
    assert len(rows) == 1
    assert rows[0].text == "final"
    assert rows[0].metadata == {"v": 2}


def test_board_keyed_and_keyless_coexist_per_channel(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    storage.add_board_entry("topic:x", "log-a")
    storage.add_board_entry("topic:x", "log-b")
    storage.add_board_entry("topic:x", "val", key="k1")
    storage.add_board_entry("topic:x", "val2", key="k2")
    assert len(storage.list_board_entries("topic:x")) == 4
    keyed = storage.list_board_entries("topic:x", key="k1")
    assert [e.text for e in keyed] == ["val"]


def test_board_list_entries_since_cursor(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    a = storage.add_board_entry("topic:c", "a")
    storage.add_board_entry("topic:c", "b")
    storage.add_board_entry("topic:c", "c")
    fresh = storage.list_board_entries("topic:c", since=a.id)
    assert [e.text for e in fresh] == ["b", "c"]


def test_board_read_channel_caps_log_and_keeps_all_cells(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    for i in range(5):
        storage.add_board_entry("topic:x", f"log-{i}")
    storage.add_board_entry("topic:x", "v1", key="k1")
    storage.add_board_entry("topic:x", "v2", key="k2")

    entries, log_total = storage.read_board_channel("topic:x", log_limit=3)
    cells = [e for e in entries if e.key]
    log = [e for e in entries if not e.key]
    assert log_total == 5
    # Every cell is kept; only the newest 3 log rows, oldest-first.
    assert {e.key for e in cells} == {"k1", "k2"}
    assert [e.text for e in log] == ["log-2", "log-3", "log-4"]


def test_board_read_channel_pages_older_with_before(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    ids = [storage.add_board_entry("topic:x", f"log-{i}").id for i in range(5)]
    storage.add_board_entry("topic:x", "v1", key="k1")

    first, log_total = storage.read_board_channel("topic:x", log_limit=2)
    assert log_total == 5
    first_log = [e for e in first if not e.key]
    assert [e.text for e in first_log] == ["log-3", "log-4"]

    # Page older than the oldest log row returned; cells omitted on older pages.
    older, _ = storage.read_board_channel(
        "topic:x", log_limit=2, before=first_log[0].id
    )
    assert [e for e in older if e.key] == []
    assert [e.text for e in older] == ["log-1", "log-2"]
    assert first_log[0].id == ids[3]


def test_board_list_channels_summarizes(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    storage.add_board_entry("topic:a", "1")
    storage.add_board_entry("topic:a", "2")
    storage.add_board_entry("topic:b", "1")
    channels = {c.channel: c for c in storage.list_board_channels()}
    assert channels["topic:a"].entry_count == 2
    assert channels["topic:b"].entry_count == 1


def test_board_clear_channel_removes_only_that_channel(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    storage.add_board_entry("topic:a", "1")
    storage.add_board_entry("topic:a", "2")
    storage.add_board_entry("topic:b", "1")
    removed = storage.clear_board_channel("topic:a")
    assert removed == 2
    assert storage.list_board_entries("topic:a") == []
    assert len(storage.list_board_entries("topic:b")) == 1


def test_board_clear_keeps_the_channel_registered(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    storage.add_board_entry("topic:a", "1", key="k1")
    storage.add_board_entry("topic:a", "2")
    storage.clear_board_channel("topic:a")
    channels = {c.channel: c for c in storage.list_board_channels()}
    # The emptied channel survives with zero entries.
    assert "topic:a" in channels
    assert channels["topic:a"].entry_count == 0


def test_board_delete_channel_removes_it_from_the_list(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    storage.add_board_entry("topic:a", "1")
    storage.add_board_entry("topic:b", "1")
    removed = storage.delete_board_channel("topic:a")
    assert removed == 1
    channels = {c.channel for c in storage.list_board_channels()}
    assert channels == {"topic:b"}
    assert storage.list_board_entries("topic:a") == []


def test_board_prune_for_session_drops_keyed_cells_keeps_log(tmp_path) -> None:
    # Keyed cells authored by s1 are pruned; keyless log posts survive.
    storage = Storage(tmp_path / "waypoint.db")
    log_post = storage.add_board_entry("topic:a", "log-mine", author_session_id="s1")
    cell = storage.add_board_entry(
        "topic:a", "cell-mine", key="k", author_session_id="s1"
    )
    storage.add_board_entry("topic:a", "theirs", author_session_id="s2")
    storage.add_board_entry("topic:a", "anon")
    removed = storage.prune_board_for_session("s1")
    assert removed == 1  # only the keyed cell
    remaining = storage.list_board_entries("topic:a")
    ids = [e.id for e in remaining]
    assert log_post.id in ids
    assert cell.id not in ids


def test_board_delete_entry_removes_one_post(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    a = storage.add_board_entry("topic:a", "keep")
    b = storage.add_board_entry("topic:a", "drop")
    cell = storage.add_board_entry("topic:a", "v", key="k")
    assert storage.delete_board_entry("topic:a", b.id) is True
    assert storage.delete_board_entry("topic:a", cell.id) is True
    remaining = storage.list_board_entries("topic:a")
    assert [e.id for e in remaining] == [a.id]


def test_board_delete_entry_wrong_channel_is_noop(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    entry = storage.add_board_entry("topic:a", "hi")
    assert storage.delete_board_entry("topic:b", entry.id) is False
    assert len(storage.list_board_entries("topic:a")) == 1


def test_board_update_entry_edits_text_and_metadata(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    entry = storage.add_board_entry("topic:a", "old", metadata={"v": 1})
    updated = storage.update_board_entry("topic:a", entry.id, "new", metadata={"v": 2})
    assert updated is not None
    assert updated.text == "new"
    assert updated.metadata == {"v": 2}
    # The original post time is preserved; an edit stamp is added.
    assert updated.created_at == entry.created_at
    assert updated.edited_at is not None


def test_board_update_entry_missing_returns_none(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    entry = storage.add_board_entry("topic:a", "hi")
    assert storage.update_board_entry("topic:a", 99999, "x") is None
    # Wrong channel is also a no-op.
    assert storage.update_board_entry("topic:b", entry.id, "x") is None
    assert storage.list_board_entries("topic:a")[0].text == "hi"


def test_board_update_entry_replace_drops_omitted_keys(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    entry = storage.add_board_entry(
        "topic:a", "cell", key="status", metadata={"state": "todo", "assignee": "x"}
    )
    updated = storage.update_board_entry(
        "topic:a", entry.id, None, metadata={"state": "done"}
    )
    assert updated is not None
    # Default (replace) semantics: omitted keys vanish.
    assert updated.metadata == {"state": "done"}


def test_board_update_entry_merge_preserves_untouched_keys(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    entry = storage.add_board_entry(
        "topic:a",
        "cell",
        key="phase",
        metadata={"current": "build", "approved": "no", "teams": "1,2"},
    )
    updated = storage.update_board_entry(
        "topic:a", entry.id, None, metadata={"approved": "yes"}, merge=True
    )
    assert updated is not None
    assert updated.metadata == {"current": "build", "approved": "yes", "teams": "1,2"}


def test_board_update_entry_unset_removes_keys(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    entry = storage.add_board_entry(
        "topic:a", "cell", key="k", metadata={"a": "1", "b": "2", "c": "3"}
    )
    updated = storage.update_board_entry(
        "topic:a", entry.id, None, metadata={"a": "9"}, merge=True, unset=["b"]
    )
    assert updated is not None
    assert updated.metadata == {"a": "9", "c": "3"}


def test_board_update_entry_unset_without_merge_keeps_other_keys(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    entry = storage.add_board_entry(
        "topic:a", "cell", key="k", metadata={"current": "build", "stale": "x"}
    )
    # unset alone (no merge, no metadata) must remove only the named key, not
    # wipe the whole blob back to {}.
    updated = storage.update_board_entry("topic:a", entry.id, None, unset=["stale"])
    assert updated is not None
    assert updated.metadata == {"current": "build"}


def test_board_update_entry_merge_with_text_updates_both(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    entry = storage.add_board_entry(
        "topic:a", "old", key="k", metadata={"a": "1", "b": "2"}
    )
    updated = storage.update_board_entry(
        "topic:a", entry.id, "new", metadata={"b": "9"}, merge=True
    )
    assert updated is not None
    assert updated.text == "new"
    assert updated.metadata == {"a": "1", "b": "9"}


def test_board_update_entry_merge_missing_returns_none(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    entry = storage.add_board_entry("topic:a", "hi", key="k", metadata={"a": "1"})
    assert (
        storage.update_board_entry("topic:a", 99999, None, {"a": "2"}, merge=True)
        is None
    )
    # Wrong channel with merge is a clean no-op, not a partial write.
    assert (
        storage.update_board_entry("topic:b", entry.id, None, {"a": "2"}, merge=True)
        is None
    )
    assert storage.list_board_entries("topic:a", key="k")[0].metadata == {"a": "1"}


def test_storage_legacy_db_gets_launch_mode_column(tmp_path) -> None:
    """A pre-launch_mode SQLite file gains the column with default 'auto'."""
    import sqlite3

    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.executescript("""
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            backend TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'managed',
            title TEXT NOT NULL,
            cwd TEXT NOT NULL,
            launch_target_id TEXT,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            last_event_at TEXT NOT NULL,
            raw_log_path TEXT NOT NULL,
            structured_log_path TEXT NOT NULL,
            transport_state TEXT NOT NULL DEFAULT '{}',
            permission_mode TEXT,
            model TEXT,
            effort TEXT,
            transport TEXT
        );
        CREATE TABLE scheduled_sessions (
            id TEXT PRIMARY KEY,
            backend TEXT NOT NULL,
            cwd TEXT NOT NULL,
            launch_target_id TEXT,
            title TEXT,
            args TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL,
            scheduled_for TEXT NOT NULL,
            spawned_session_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            last_error TEXT
        );
        CREATE TABLE events (
            session_id TEXT NOT NULL,
            sequence INTEGER NOT NULL,
            ts TEXT NOT NULL,
            kind TEXT NOT NULL,
            text TEXT,
            metadata TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY (session_id, sequence)
        );
        """)
    conn.commit()
    conn.close()

    Storage(db_path)

    conn = sqlite3.connect(db_path)
    try:
        cols = {row[1]: row for row in conn.execute("PRAGMA table_info(sessions)")}
        assert "launch_mode" in cols
        sched_cols = {
            row[1]: row for row in conn.execute("PRAGMA table_info(scheduled_sessions)")
        }
        assert "launch_mode" in sched_cols
        # Inserting a row without specifying launch_mode should pick up the default.
        now = datetime.now(UTC).isoformat()
        conn.execute(
            "INSERT INTO sessions (id, backend, title, cwd, status, created_at, "
            "updated_at, last_event_at, raw_log_path, structured_log_path, transport) "
            "VALUES (?, 'codex', 't', '/tmp', 'idle', ?, ?, ?, '/tmp/raw.log', "
            "'/tmp/events.jsonl', 'codex_app_server')",
            ("s1", now, now, now),
        )
        conn.commit()
        row = conn.execute(
            "SELECT launch_mode FROM sessions WHERE id = 's1'"
        ).fetchone()
        assert row[0] == LaunchMode.AUTO.value
    finally:
        conn.close()


def test_storage_legacy_db_gets_resolved_model_column(tmp_path) -> None:
    """A pre-resolved_model SQLite file gains the column, reading null safely."""
    import sqlite3

    db_path = tmp_path / "legacy_resolved_model.db"
    conn = sqlite3.connect(db_path)
    conn.executescript("""
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            backend TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'managed',
            title TEXT NOT NULL,
            cwd TEXT NOT NULL,
            launch_target_id TEXT,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            last_event_at TEXT NOT NULL,
            raw_log_path TEXT NOT NULL,
            structured_log_path TEXT NOT NULL,
            transport_state TEXT NOT NULL DEFAULT '{}',
            permission_mode TEXT,
            model TEXT,
            effort TEXT,
            transport TEXT
        );
        """)
    conn.commit()
    now = datetime.now(UTC).isoformat()
    conn.execute(
        "INSERT INTO sessions (id, backend, title, cwd, status, created_at, "
        "updated_at, last_event_at, raw_log_path, structured_log_path, model, "
        "transport) "
        "VALUES (?, 'claude_code', 't', '/tmp', 'idle', ?, ?, ?, '/tmp/raw.log', "
        "'/tmp/events.jsonl', 'sonnet', 'tmux')",
        ("legacy-1", now, now, now),
    )
    conn.commit()
    conn.close()

    storage = Storage(db_path)

    cols = {row[1] for row in storage.connection.execute("PRAGMA table_info(sessions)")}
    assert "resolved_model" in cols

    loaded = storage.get_session("legacy-1")
    assert loaded is not None
    assert loaded.model == "sonnet"
    assert loaded.resolved_model is None

    updated = storage.update_session("legacy-1", resolved_model="claude-sonnet-5")
    assert updated.resolved_model == "claude-sonnet-5"


# ── board history / author_label / keep_last ────────────────────────────────


def test_board_author_label_round_trips(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    entry = storage.add_board_entry(
        "topic:a", "hello", author_session_id="s1", author_label="My Session"
    )
    assert entry.author_label == "My Session"
    loaded = storage.list_board_entries("topic:a")
    assert loaded[0].author_label == "My Session"


def test_board_author_label_survives_session_delete(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    _make_session(storage, "s1", "Worker One")
    entry = storage.add_board_entry(
        "topic:a", "done", author_session_id="s1", author_label="Worker One"
    )
    delete_session(storage, "s1")
    # Log post survives; author_label still readable.
    remaining = storage.list_board_entries("topic:a")
    assert len(remaining) == 1
    assert remaining[0].id == entry.id
    assert remaining[0].author_label == "Worker One"


def test_board_clear_keep_last_retains_n_newest_log_posts(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    ids = [storage.add_board_entry("topic:a", f"log-{i}").id for i in range(5)]
    # Also add a keyed cell (always dropped by clear).
    storage.add_board_entry("topic:a", "val", key="k1")
    removed = storage.clear_board_channel("topic:a", keep_last=3)
    remaining = storage.list_board_entries("topic:a")
    # Cell is gone; 2 oldest log posts dropped; 3 newest kept.
    assert all(e.key is None for e in remaining)
    remaining_ids = [e.id for e in remaining]
    assert ids[0] not in remaining_ids
    assert ids[1] not in remaining_ids
    assert ids[2] in remaining_ids
    assert ids[3] in remaining_ids
    assert ids[4] in remaining_ids
    assert removed == 3  # 2 old log + 1 cell


def test_board_clear_keep_last_fewer_posts_than_n_only_drops_cells(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    log_id = storage.add_board_entry("topic:a", "only-post").id
    storage.add_board_entry("topic:a", "cell", key="k")
    removed = storage.clear_board_channel("topic:a", keep_last=10)
    remaining = storage.list_board_entries("topic:a")
    assert len(remaining) == 1
    assert remaining[0].id == log_id
    assert removed == 1  # only the cell


def test_board_regression_log_post_survives_session_delete_and_list(tmp_path) -> None:
    # Regression for the original bug: a keyless "done" log post must survive
    # session delete, and list_board_entries must surface it.
    storage = Storage(tmp_path / "waypoint.db")
    _make_session(storage, "worker", "worker-session")
    log_post = storage.add_board_entry(
        "job:test",
        "task 1 done",
        author_session_id="worker",
        author_label="worker-session",
    )
    storage.add_board_entry(
        "job:test", "running", key="status", author_session_id="worker"
    )
    storage.prune_board_for_session("worker")
    delete_session(storage, "worker")
    entries = storage.list_board_entries("job:test")
    assert any(e.id == log_post.id for e in entries)
    log_entries = [e for e in entries if e.key is None]
    assert len(log_entries) == 1
    assert log_entries[0].text == "task 1 done"


def test_init_creates_performance_indexes(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    names = {
        row["name"]
        for row in storage.connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
        ).fetchall()
    }
    assert {
        "idx_sessions_spawner",
        "idx_sessions_status_last_event",
        "idx_sessions_pinned",
        "idx_sessions_history",
        "idx_board_author",
        "idx_scheduled_status",
        "idx_events_tool_use_id",
        "idx_events_tool_name",
    } <= names


def test_update_session_returns_updated_record(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    _make_session(storage, "session-upd", "before")
    updated = storage.update_session("session-upd", title="after")
    assert updated.title == "after"
    reloaded = storage.get_session("session-upd")
    assert reloaded is not None
    assert reloaded.title == "after"


def test_update_session_raises_keyerror_for_missing(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    with pytest.raises(KeyError):
        storage.update_session("does-not-exist", title="x")


def test_update_session_legacy_path_without_returning(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Exercise the fallback for SQLite < 3.35 that lacks UPDATE ... RETURNING.
    monkeypatch.setattr("waypoint.storage._SUPPORTS_RETURNING", False)
    storage = Storage(tmp_path / "waypoint.db")
    _make_session(storage, "session-legacy", "before")

    updated = storage.update_session("session-legacy", title="after")
    assert updated.title == "after"
    reloaded = storage.get_session("session-legacy")
    assert reloaded is not None
    assert reloaded.title == "after"

    with pytest.raises(KeyError):
        storage.update_session("missing-legacy", title="x")


# ── maintenance tests ───────────────────────────────────────────────────────


def test_db_stats(tmp_path) -> None:
    storage, now = _seed_session(tmp_path)
    _append(
        storage, "sess", sequence=1, kind=EventKind.AGENT_OUTPUT, text="hello", ts=now
    )

    stats = storage.db_stats()
    assert "events" in stats
    assert stats["events"]["row_count"] == 1
    assert stats["events_by_kind"] == {EventKind.AGENT_OUTPUT: 1}
    assert stats["events_by_session"] == {"sess": 1}
    assert "fs_footprint" in stats
    assert "db_size_bytes" in stats["fs_footprint"]


def test_scan_orphan_session_dirs(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir()

    # Live session
    _make_session(storage, "live-1", "Live")
    (sessions_dir / "live-1").mkdir()

    # Orphan session
    (sessions_dir / "orphan-1").mkdir()
    (sessions_dir / "orphan-2").mkdir()

    orphans = storage.scan_orphan_session_dirs(sessions_dir)
    orphan_names = {p.name for p in orphans}
    assert orphan_names == {"orphan-1", "orphan-2"}


def test_scan_structured_logs(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    sessions_dir = tmp_path / "sessions"
    (sessions_dir / "s1").mkdir(parents=True)
    (sessions_dir / "s1" / "events.jsonl").write_text("{}\n")
    (sessions_dir / "s1" / "raw.log").write_text("ignored")
    (sessions_dir / "s2").mkdir()  # no events.jsonl

    logs = storage.scan_structured_logs(sessions_dir)
    assert [p.name for p in logs] == ["events.jsonl"]
    assert logs[0].parent.name == "s1"
    assert storage.scan_structured_logs(tmp_path / "missing") == []


def test_delete_events_for_filters(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    now = datetime.now(UTC)

    # Create two sessions with different transports/statuses
    _make_session(storage, "sess-1", "Target")
    storage.update_session("sess-1", transport="tmux", status=SessionStatus.EXITED)
    _make_session(storage, "sess-2", "Keep")
    storage.update_session(
        "sess-2", transport="claude_tty", status=SessionStatus.RUNNING
    )

    # Append events
    _append(
        storage,
        "sess-1",
        sequence=1,
        kind=EventKind.AGENT_OUTPUT,
        text="delete-this",
        ts=now,
    )
    _append(
        storage,
        "sess-1",
        sequence=2,
        kind=EventKind.USER_INPUT,
        text="keep-this",
        ts=now,
    )
    _append(
        storage,
        "sess-2",
        sequence=1,
        kind=EventKind.AGENT_OUTPUT,
        text="keep-this-too",
        ts=now,
    )

    count = storage.delete_events_for(
        transports=["tmux"],
        statuses=[SessionStatus.EXITED],
    )
    assert count == 1

    remaining = [e.text for e in storage.list_events("sess-1")] + [
        e.text for e in storage.list_events("sess-2")
    ]
    assert set(remaining) == {"keep-this", "keep-this-too"}


def test_delete_events_for_dry_run(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    now = datetime.now(UTC)
    _make_session(storage, "sess-1", "Target")
    storage.update_session("sess-1", transport="tmux", status=SessionStatus.EXITED)
    _append(
        storage,
        "sess-1",
        sequence=1,
        kind=EventKind.AGENT_OUTPUT,
        text="target",
        ts=now,
    )

    # Dry run should return count but not delete
    count = storage.delete_events_for(transports=["tmux"], dry_run=True)
    assert count == 1
    assert len(storage.list_events("sess-1")) == 1


def test_delete_events_for_older_than(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    now = datetime.now(UTC)

    _make_session(storage, "stale", "Stale")
    _append(storage, "stale", sequence=1, kind=EventKind.AGENT_OUTPUT, text="x", ts=now)
    storage.update_session(
        "stale", transport="tmux", last_event_at=now - timedelta(days=10)
    )
    _make_session(storage, "fresh", "Fresh")
    _append(storage, "fresh", sequence=1, kind=EventKind.AGENT_OUTPUT, text="y", ts=now)
    storage.update_session("fresh", transport="tmux", last_event_at=now)

    count = storage.delete_events_for(
        transports=["tmux"], older_than=now - timedelta(days=1)
    )
    assert count == 1
    assert storage.list_events("stale") == []
    assert [e.text for e in storage.list_events("fresh")] == ["y"]

    # A non-dry-run trim with no older_than now removes fresh's remaining event.
    count2 = storage.delete_events_for(transports=["tmux"], dry_run=False)
    assert count2 == 1
    assert storage.list_events("fresh") == []


def test_usage_limit_source_defaults_plugin_for_old_rows(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    _make_session(storage, "sess-usage-default", "Default")
    loaded = storage.get_session("sess-usage-default")
    assert loaded is not None
    assert loaded.usage_limit_source == "plugin"
    assert loaded.usage_provider_id is None
    assert loaded.usage_provider_account_key is None


def test_usage_provider_selection_round_trip(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    now = datetime.now(UTC)
    storage.create_session(
        SessionRecord(
            id="sess-usage-provider",
            backend="codex",
            source=SessionSource.MANAGED,
            title="Provider-selected",
            cwd="/tmp",
            status=SessionStatus.RUNNING,
            created_at=now,
            updated_at=now,
            last_event_at=now,
            raw_log_path="/tmp/raw.log",
            structured_log_path="/tmp/events.jsonl",
            usage_limit_source="usage_provider",
            usage_provider_id="lumid",
            usage_provider_account_key="hmac:v1:abc123",
        )
    )
    loaded = storage.get_session("sess-usage-provider")
    assert loaded is not None
    assert loaded.usage_limit_source == "usage_provider"
    assert loaded.usage_provider_id == "lumid"
    assert loaded.usage_provider_account_key == "hmac:v1:abc123"

    updated = storage.update_session(
        "sess-usage-provider",
        usage_limit_source="plugin",
        usage_provider_id=None,
        usage_provider_account_key=None,
    )
    assert updated.usage_limit_source == "plugin"
    assert updated.usage_provider_id is None


def test_schedule_usage_provider_selection_round_trip(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    now = datetime.now(UTC)
    schedule = ScheduledSessionRecord(
        id="sched-usage-provider",
        backend="codex",
        cwd="/tmp/project",
        scheduled_at=now + timedelta(minutes=5),
        created_at=now,
        status=ScheduleStatus.PENDING,
        usage_limit_source="usage_provider",
        usage_provider_id="lumid",
        usage_provider_account_key="hmac:v1:def456",
    )
    storage.create_schedule(schedule)
    loaded = storage.get_schedule("sched-usage-provider")
    assert loaded is not None
    assert loaded.usage_limit_source == "usage_provider"
    assert loaded.usage_provider_id == "lumid"
    assert loaded.usage_provider_account_key == "hmac:v1:def456"


def test_vacuum_runs_without_error(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    storage.vacuum()  # Should not raise


def test_events_by_metadata_filters_orders_and_bounds(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    _make_session(storage, "s1", "one")
    _make_session(storage, "s2", "two")

    def append(session_id: str, metadata: dict) -> int:
        return storage.append_event(
            EventRecord(
                session_id=session_id,
                ts=datetime.now(UTC),
                kind=EventKind.SYSTEM_NOTE,
                text="",
                metadata=metadata,
                sequence=storage.next_sequence(session_id),
            )
        ).sequence

    first = append("s1", {"item_type": "plan"})
    append("s1", {"item_type": "agentMessage"})
    second = append("s1", {"item_type": "plan"})
    decided = append("s1", {"plan_decision": "accept"})
    append("s2", {"item_type": "plan"})

    def sequences(*args, **kwargs) -> list[int]:
        return [e.sequence for e in storage.events_by_metadata("s1", *args, **kwargs)]

    assert sequences("item_type", "plan") == [first, second]
    assert sequences("item_type", "plan", newest_first=True) == [second, first]
    assert sequences("item_type", "plan", newest_first=True, limit=1) == [second]
    assert sequences("item_type", "plan", after_sequence=first) == [second]
    assert sequences("plan_decision") == [decided]
    assert sequences("missing") == []
    assert storage.events_by_metadata("elsewhere", "item_type", "plan") == []


def _noted(
    session_id: str, sequence: int, text: str, **metadata: object
) -> EventRecord:
    return EventRecord(
        session_id=session_id,
        ts=datetime(2026, 1, 1, tzinfo=UTC),
        kind=EventKind.SYSTEM_NOTE,
        text=text,
        metadata=metadata,
        sequence=sequence,
    )


def test_a_clone_makes_room_for_its_notes_and_moves_what_points_at_events(
    tmp_path,
) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    for session_id in ("sess", "fork", "empty"):
        _make_session(storage, session_id, session_id)
    storage.append_event(_noted("sess", 1, "one"))
    storage.append_event(
        _noted("sess", 2, "two", not_delivered=1, whole_item_through=2, other=1)
    )
    storage.set_conversation_from("sess", 2)
    notes = [
        _noted("sess", 0, "from", kept_through=2),
        _noted("sess", 0, "summary"),
    ]

    assert storage.clone_events("sess", "fork", None, notes) == 4
    # A note's own reference moves with the events it names.
    assert storage.kept_through("fork") == 4
    assert storage.kept_through("sess") is None

    events = storage.list_events("fork")
    assert [(e.sequence, e.text) for e in events] == [
        (1, "from"),
        (2, "summary"),
        (3, "one"),
        (4, "two"),
    ]
    moved = events[3].metadata
    assert (moved["not_delivered"], moved["whole_item_through"]) == (3, 4)
    assert moved["other"] == 1
    assert "not_delivered" not in events[2].metadata
    assert storage.conversation_from("fork") == 4
    assert storage.next_sequence("fork") == 5
    # The source's own are as they were.
    assert [e.sequence for e in storage.list_events("sess")] == [1, 2]

    # With no event copied, nothing says where a conversation starts.
    assert storage.clone_events("sess", "empty", frozenset(), notes) == 2
    assert storage.conversation_from("empty") is None


def test_renaming_item_ids_changes_those_the_rename_knows(tmp_path) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    _make_session(storage, "sess", "sess")
    for sequence, item_id in enumerate(("old", "other"), start=1):
        storage.append_event(_noted("sess", sequence, "", item_id=item_id))
    storage.append_event(_noted("sess", 3, "no id"))

    storage.rename_item_ids("sess", {"old": "new"}.get)

    assert [e.metadata.get("item_id") for e in storage.list_events("sess")] == [
        "new",
        "other",
        None,
    ]


@pytest.mark.parametrize(
    "kinds",
    [
        ["user_input", "agent_output"],
        ["note"],
        ["note", "user_input", "agent_output"],
        ["user_input", "note", "system_note", "tool_call"],
        ["note", "user_input", "note", "agent_output"],
        ["origin", "user_input"],
        ["note", "origin"],
    ],
)
def test_the_compaction_trace_says_what_the_whole_transcript_does(
    tmp_path, kinds: list[str]
) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    _make_session(storage, "sess", "sess")
    note = "Context compacted"
    for sequence, kind in enumerate(kinds, start=1):
        event = _noted("sess", sequence, "")
        if kind == "note":
            event.text = f"{note} (auto)"
        elif kind == "origin":
            event.metadata = {"compacted_at": "2026-01-01T00:00:00+00:00"}
        else:
            event.kind = EventKind(kind)
        storage.append_event(event)

    trace = storage.compaction_trace("sess", note)

    assert noted_compaction(trace, note) == noted_compaction(
        storage.list_events("sess"), note
    )
    assert len(trace) <= 2
