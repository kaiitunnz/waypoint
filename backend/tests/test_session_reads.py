"""The session lists read only what they return, off the event loop."""

import asyncio
import math
import sqlite3
import threading
import weakref
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from waypoint.api import create_app
from waypoint.context_watch.contracts import WatchConfig, WatchRecord
from waypoint.schemas import (
    EventKind,
    EventRecord,
    ProviderRateLimitUsage,
    ProviderUsageDashboardBucket,
    ProviderUsageStatus,
    SessionRateLimitUsage,
    SessionRecord,
    SessionSource,
    SessionStatus,
    TokenUsageInit,
    TokenUsageRecord,
    UsageWindow,
)
from waypoint.settings import Settings
from waypoint.storage import Storage
from waypoint.usage_dashboard import add_provider_usage, build_dashboard

BASE = datetime(2026, 1, 1, tzinfo=UTC)
LATER = BASE + timedelta(hours=1)
USAGE_INIT = TokenUsageInit(coverage="entire_waypoint_session", observed_from=BASE)

# root -> a -> b and root -> c; x and y spawned each other; ``self`` spawned
# itself; ``orphan``'s spawner is gone.
SPAWNERS = {
    "root": None,
    "a": "root",
    "b": "a",
    "c": "root",
    "x": "y",
    "y": "x",
    "self": "self",
    "orphan": "gone",
    "other": None,
}
TAGS = {
    "a": {"role": "qa"},
    "b": {"role": "qa", "overflow": ""},
    "c": {"role": "dev"},
}
# Floats whose text differs between encoders, and ones JSON has no literal for.
PERCENTS = [3e-05, 1e-07, 1e22, math.inf, math.nan, 12.0, -0.0]
# Two accounts, a reading that names none, and a session with no reading.
NOTES = [["one@example.invalid", "plan: pro"], ["two@example.invalid"], [], None]


def _record(session_id: str, **fields: Any) -> SessionRecord:
    values: dict[str, Any] = {
        "id": session_id,
        "backend": "codex",
        "source": SessionSource.MANAGED,
        "title": session_id,
        "cwd": "/work/proj",
        "status": SessionStatus.IDLE,
        "created_at": BASE,
        "updated_at": BASE,
        "last_event_at": BASE,
        "raw_log_path": "/tmp/raw.log",
        "structured_log_path": "/tmp/events.jsonl",
    }
    return SessionRecord(**(values | fields))


def _reading(index: int) -> SessionRateLimitUsage | None:
    notes = NOTES[index % len(NOTES)]
    if notes is None:
        return None
    window = UsageWindow(
        id="w", label="5h", used_percent=PERCENTS[index % len(PERCENTS)]
    )
    return SessionRateLimitUsage(
        source="codex",
        # Readings of one account tie, so the read order picks the freshest.
        updated_at=BASE + timedelta(minutes=index % 2),
        windows=[window],
        notes=notes,
    )


class _Providers:
    """One provider account, as the provider service publishes it."""

    def dashboard_buckets(self) -> list[ProviderUsageDashboardBucket]:
        return [
            ProviderUsageDashboardBucket(
                provider_id="lumid",
                provider_type="lumid",
                provider_label="Lumid",
                account_key="digest",
                account_label="made-up",
                snapshot=ProviderRateLimitUsage(source_id="lumid", updated_at=BASE),
            )
        ]

    def statuses(self) -> list[ProviderUsageStatus]:
        return [
            ProviderUsageStatus(
                provider_id="lumid",
                provider_type="lumid",
                provider_label="Lumid",
                enabled=True,
            )
        ]

    async def refresh_all(self, *, force: bool) -> list[object]:
        return []


def _app(tmp_path: Path) -> FastAPI:
    app = create_app(Settings(data_dir=tmp_path / "data"))
    storage = app.state.context.storage
    for index, (session_id, spawner) in enumerate(SPAWNERS.items()):
        storage.create_session(
            _record(
                session_id,
                title=f"{session_id} é 漢 🚀",
                # Pairs tie on both sort keys.
                created_at=BASE + timedelta(minutes=index // 2),
                last_event_at=BASE + timedelta(minutes=index // 2),
                spawner_session_id=spawner,
                tags=TAGS.get(session_id, {}),
                launch_env={"SECRET": "not-listed"},
                transport_state={"ratio": 2.5e-05, "_sa_key": None},
                rate_limit_usage=_reading(index),
            )
        )
    storage.record_token_usage(
        "a",
        TokenUsageRecord(record_id="turn", source="codex", observed_at=LATER),
        init=USAGE_INIT,
    )
    storage.context_watches.save(
        WatchRecord(target_id="b", config=WatchConfig(lead_id="root"))
    )
    return app


def _client(app: FastAPI) -> httpx.AsyncClient:
    token = app.state.context.tokens.issue().token
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
    )


async def _as_fastapi_encodes(payload: Any) -> bytes:
    """``payload`` as a route returning it sends it."""
    reference = FastAPI()

    @reference.get("/")
    async def route() -> Any:
        return payload

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=reference), base_url="http://test"
    ) as client:
        return (await client.get("/")).content


def _descendants(records: Sequence[SessionRecord], root: str) -> set[str]:
    found: set[str] = set()
    frontier = [root]
    while frontier:
        parent = frontier.pop()
        for record in records:
            if record.spawner_session_id == parent and record.id not in found:
                found.add(record.id)
                frontier.append(record.id)
    return found - {root}


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"tag": "role=qa"},
        {"tag": ["role=qa", "overflow"]},
        {"spawned_by": "root"},
        {"spawned_by": "root", "recursive": "true"},
        {"spawned_by": "root", "recursive": "true", "tag": "role"},
        {"recursive": "true"},
    ],
)
async def test_the_list_is_what_a_plain_build_answers(
    tmp_path: Path, params: dict[str, Any]
) -> None:
    app = _app(tmp_path)
    records = app.state.context.storage.list_sessions()
    if spawner := params.get("spawned_by"):
        if "recursive" in params:
            wanted = _descendants(records, spawner)
            records = [r for r in records if r.id in wanted]
        else:
            records = [r for r in records if r.spawner_session_id == spawner]
    tags = params.get("tag", [])
    for spec in [tags] if isinstance(tags, str) else tags:
        key, sep, value = spec.partition("=")
        records = [
            r for r in records if key in r.tags and (not sep or r.tags[key] == value)
        ]

    async with _client(app) as client:
        response = await client.get("/api/sessions", params=params)

    assert response.headers["content-type"] == "application/json"
    assert response.content == await _as_fastapi_encodes(
        {"sessions": [r.model_dump(mode="json") for r in records]}
    )


@pytest.mark.parametrize(
    ("params", "listed", "read"),
    [
        ({"spawned_by": "root"}, {"a", "c"}, {"a", "c"}),
        ({"spawned_by": "root", "recursive": "true"}, {"a", "b", "c"}, None),
        ({"spawned_by": "a", "recursive": "true"}, {"b"}, None),
        ({"spawned_by": "x", "recursive": "true"}, {"y"}, None),
        ({"spawned_by": "self"}, {"self"}, None),
        ({"spawned_by": "self", "recursive": "true"}, set(), None),
        ({"spawned_by": "no-such-id"}, set(), None),
        ({"spawned_by": "no-such-id", "recursive": "true"}, set(), None),
        ({"spawned_by": "root", "tag": "role=qa"}, {"a"}, {"a", "c"}),
        (
            {"spawned_by": "root", "recursive": "true", "tag": ["role=qa", "overflow"]},
            {"b"},
            {"a", "b", "c"},
        ),
    ],
)
async def test_a_spawn_filter_reads_only_the_sessions_spawned(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    params: dict[str, Any],
    listed: set[str],
    read: set[str] | None,
) -> None:
    app = _app(tmp_path)
    storage = app.state.context.storage
    built: list[str] = []
    build = storage._session_from_row

    def count(row: sqlite3.Row) -> SessionRecord:
        built.append(row["id"])
        return build(row)

    monkeypatch.setattr(storage, "_session_from_row", count)

    async with _client(app) as client:
        response = await client.get("/api/sessions", params=params)

    assert {s["id"] for s in response.json()["sessions"]} == listed
    assert sorted(built) == sorted(listed if read is None else read)


@pytest.mark.parametrize("recursive", [False, True])
def test_a_spawn_filter_searches_sessions_by_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recursive: bool
) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    statements: list[str] = []
    reader = storage._reader

    @contextmanager
    def traced() -> Iterator[sqlite3.Connection]:
        with reader() as connection:
            connection.set_trace_callback(statements.append)
            yield connection

    monkeypatch.setattr(storage, "_reader", traced)
    list(storage.iter_sessions(spawned_by="root", recursive=recursive))

    plan = storage.connection.execute(f"EXPLAIN QUERY PLAN {statements[-1]}")
    scans = [row["detail"] for row in plan if row["detail"].startswith("SCAN")]
    assert set(scans) <= {"SCAN subtree"}


def _watch_reading(storage: Storage, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """``queried`` per statement run and ``built`` per record built, and whatever
    was wrong with where either happened."""
    seen: list[str] = []
    build = storage._session_from_row
    reader = storage._reader

    def check() -> None:
        try:
            asyncio.get_running_loop()
            seen.append("on the event loop")
        except RuntimeError:
            pass
        free: list[bool] = []

        def take() -> None:
            if storage._lock.acquire(timeout=1):
                free.append(True)
                storage._lock.release()

        other = threading.Thread(target=take)
        other.start()
        other.join()
        if not free:
            seen.append("holding the storage lock")

    def watched_build(row: sqlite3.Row) -> SessionRecord:
        check()
        seen.append("built")
        return build(row)

    def watched_statement(statement: str) -> None:
        check()
        seen.append("queried")

    @contextmanager
    def watched_reader() -> Iterator[sqlite3.Connection]:
        with reader() as connection:
            connection.set_trace_callback(watched_statement)
            yield connection

    monkeypatch.setattr(storage, "_session_from_row", watched_build)
    monkeypatch.setattr(storage, "_reader", watched_reader)
    return seen


@pytest.mark.parametrize(
    "params", [{}, {"tag": "role"}, {"spawned_by": "root", "recursive": "true"}]
)
async def test_a_list_is_built_off_the_loop_and_without_the_storage_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, params: dict[str, Any]
) -> None:
    app = _app(tmp_path)
    seen = _watch_reading(app.state.context.storage, monkeypatch)

    async with _client(app) as client:
        await client.get("/api/sessions", params=params)

    assert set(seen) == {"queried", "built"}


@pytest.mark.parametrize(
    ("path", "params"),
    [("/api/sessions", {}), ("/api/sessions", {"tag": "role"}), ("/api/usage", {})],
)
async def test_a_large_read_keeps_no_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    params: dict[str, Any],
) -> None:
    app = _app(tmp_path)
    storage = app.state.context.storage
    built: list[weakref.ref[SessionRecord]] = []
    alive: list[int] = []
    build = storage._session_from_row

    def count_alive(row: sqlite3.Row) -> SessionRecord:
        alive.append(sum(ref() is not None for ref in built))
        record = build(row)
        built.append(weakref.ref(record))
        return record

    monkeypatch.setattr(storage, "_session_from_row", count_alive)

    async with _client(app) as client:
        await client.get(path, params=params)

    # At most the ones the loops over them still name.
    assert len(built) > 4 and max(alive) <= 2


def _write_from_another_process(storage: Storage) -> None:
    with closing(sqlite3.connect(storage.database_path)) as other:
        other.execute("UPDATE sessions SET title = 'renamed' WHERE id = 'a'")
        other.commit()


WRITES: dict[str, Callable[[Storage], object]] = {
    "create": lambda s: s.create_session(_record("new")),
    "update": lambda s: s.update_session("a", title="renamed"),
    "read marker": lambda s: s.mark_session_read("a", LATER),
    "token usage": lambda s: s.record_token_usage(
        "a",
        TokenUsageRecord(record_id="next", source="codex", observed_at=LATER),
        init=USAGE_INIT,
    ),
    "event": lambda s: s.append_event(
        EventRecord(
            session_id="a",
            ts=LATER,
            kind=EventKind.AGENT_OUTPUT,
            text="done",
            sequence=s.next_sequence("a"),
        )
    ),
    "context watch": lambda s: s.context_watches.delete("b"),
    "delete": lambda s: s.delete_session("a"),
    "another process": _write_from_another_process,
}


@pytest.mark.parametrize("write", WRITES.values(), ids=WRITES.keys())
async def test_a_write_is_in_the_next_list(
    tmp_path: Path, write: Callable[[Storage], object]
) -> None:
    app = _app(tmp_path)
    storage = app.state.context.storage

    async with _client(app) as client:
        before = await client.get("/api/sessions")
        write(storage)
        after = await client.get("/api/sessions")

    assert after.content != before.content
    assert after.content == await _as_fastapi_encodes(
        {"sessions": [r.model_dump(mode="json") for r in storage.list_sessions()]}
    )


async def _no_probe(session_id: str) -> None:
    return None


@pytest.mark.parametrize(
    ("method", "path"), [("GET", "/api/usage"), ("POST", "/api/usage/refresh")]
)
async def test_usage_is_what_a_plain_build_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, path: str
) -> None:
    app = _app(tmp_path)
    runtime = app.state.context.runtime
    providers = _Providers()
    monkeypatch.setattr(runtime, "usage_providers", providers)
    monkeypatch.setattr(runtime, "refresh_rate_limit_usage", _no_probe)
    sessions = runtime.storage.list_sessions()
    expected = add_provider_usage(
        build_dashboard(sessions, runtime.registry), providers
    )

    async with _client(app) as client:
        response = await client.request(method, path)

    assert [b.origin for b in expected.buckets][-2:] == ["session", "provider"]
    assert response.content == await _as_fastapi_encodes(
        expected.model_dump(mode="json")
    )


@pytest.mark.parametrize(
    ("method", "path"), [("GET", "/api/usage"), ("POST", "/api/usage/refresh")]
)
async def test_usage_reads_the_sessions_with_a_reading_off_the_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, path: str
) -> None:
    app = _app(tmp_path)
    runtime = app.state.context.runtime
    monkeypatch.setattr(runtime, "refresh_rate_limit_usage", _no_probe)
    with_reading = [s for s in runtime.storage.list_sessions() if s.rate_limit_usage]
    seen = _watch_reading(runtime.storage, monkeypatch)

    async with _client(app) as client:
        await client.request(method, path)

    reads = 2 if method == "POST" else 1
    assert set(seen) == {"queried", "built"}
    assert seen.count("built") == reads * len(with_reading)
