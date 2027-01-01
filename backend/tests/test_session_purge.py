"""Deletes and long reads leave the rest of the backend answering."""

import asyncio
import sqlite3
import threading
from collections.abc import Awaitable, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import pytest

from restore_harness import add_session, make_runtime, set_column, started, until
from waypoint import api
from waypoint.api import create_app
from waypoint.schemas import EventKind, EventRecord, SessionSource, SessionStatus
from waypoint.settings import Settings
from waypoint.storage import Storage
from waypoint.telemetry import aggregate as telemetry_aggregate
from waypoint.telemetry.facts import FactDimensions, ToolCallFact, TurnFact, TurnKind

_DAY_ONE = datetime(2026, 3, 1, 12, tzinfo=UTC)


@pytest.fixture
def small_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("waypoint.storage._PURGE_EVENT_BATCH", 3)
    monkeypatch.setattr("waypoint.telemetry.store._DELETE_FACT_BATCH", 2)


_DIMS = FactDimensions(
    backend="codex",
    repo_name="waypoint",
    source=SessionSource.MANAGED,
    transport="codex_app_server",
    spawner_session_id=None,
    is_child=False,
)


def _fill(storage: Storage, session_id: str, count: int = 8) -> None:
    for n in range(count):
        at = _DAY_ONE + timedelta(days=n % 3, minutes=n)
        storage.append_event(
            EventRecord(
                session_id=session_id,
                ts=at,
                kind=EventKind.AGENT_OUTPUT,
                text=f"message {n}",
                metadata={},
                sequence=n + 1,
            )
        )
        storage.telemetry.ingest_facts(
            [
                (
                    TurnFact(
                        fact_id=f"{session_id}-t{n}",
                        source="codex",
                        session_id=session_id,
                        occurred_at=at,
                        dims=_DIMS,
                        turn_kind=TurnKind.AGENT,
                    ),
                    {"team": "a"},
                ),
                (
                    ToolCallFact(
                        fact_id=f"{session_id}-c{n}",
                        source="codex",
                        session_id=session_id,
                        occurred_at=at,
                        dims=_DIMS,
                        tool_name="bash",
                    ),
                    {},
                ),
            ]
        )


def _count(storage: Storage, table: str, session_id: str) -> int:
    query = f"SELECT COUNT(*) FROM {table} WHERE session_id = ?"
    return int(storage.connection.execute(query, (session_id,)).fetchone()[0])


def _rollups(storage: Storage) -> list[tuple[Any, ...]]:
    rows = storage.connection.execute("SELECT * FROM telemetry_daily_rollup")
    return sorted(tuple(row) for row in rows.fetchall())


@pytest.mark.usefixtures("small_batches")
def test_a_purge_leaves_the_rollups_a_rebuild_would(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path, telemetry_enabled=True)
    storage = runtime.storage
    for name in ("gone", "kept"):
        add_session(runtime, name, status=SessionStatus.EXITED)
        _fill(storage, name)
    # A partial fact counts in no rollup.
    partial = TurnFact(
        fact_id="kept-partial",
        source="codex",
        session_id="kept",
        occurred_at=_DAY_ONE,
        dims=_DIMS,
        turn_kind=TurnKind.AGENT,
        partial=True,
    )
    storage.telemetry.ingest_facts([(partial, {})])

    assert storage.delete_session_record("gone")

    assert storage.get_session("gone") is None
    assert storage.sessions_to_purge() == ["gone"]
    assert _count(storage, "events", "gone") == 8

    storage.purge_session_data("gone")

    assert storage.sessions_to_purge() == []
    assert _count(storage, "events", "gone") == 0
    assert _count(storage, "telemetry_facts", "gone") == 0
    assert _count(storage, "events", "kept") == 8
    assert _count(storage, "telemetry_facts", "kept") == 17
    purged = _rollups(storage)
    assert purged
    storage.telemetry.rebuild_rollups_from_facts()
    assert _rollups(storage) == purged


@pytest.mark.usefixtures("small_batches")
def test_a_fact_revised_while_its_session_is_purged_leaves_no_rollup(
    tmp_path: Path,
) -> None:
    storage = Storage(tmp_path / "waypoint.db")
    _fill(storage, "gone")
    _fill(storage, "kept")
    revised: list[int] = []

    def revise_the_last_day_once() -> bool:
        if not revised:
            # Another model and another day, for a fact no batch has taken yet.
            fact = TurnFact(
                fact_id="gone-t5",
                source="codex",
                session_id="gone",
                occurred_at=_DAY_ONE + timedelta(days=5),
                dims=_DIMS,
                turn_kind=TurnKind.AGENT,
                model_at_turn="gpt",
                revision=2,
            )
            revised.append(storage.telemetry.ingest_facts([(fact, {})]))
        return True

    assert storage.telemetry.delete_session("gone", revise_the_last_day_once)

    assert revised == [1]
    purged = _rollups(storage)
    storage.telemetry.rebuild_rollups_from_facts()
    assert _rollups(storage) == purged


async def test_a_delete_drops_the_facts_still_queued_for_the_session(
    tmp_path: Path,
) -> None:
    runtime = make_runtime(tmp_path, telemetry_enabled=True)
    ingester = runtime.telemetry_ingester
    assert ingester is not None
    for name in ("gone", "kept"):
        add_session(runtime, name, status=SessionStatus.EXITED)
        ingester.derive_from_session_created(runtime.get_session(name))

    await runtime.delete("gone")
    await ingester.stop()

    assert _count(runtime.storage, "telemetry_facts", "gone") == 0
    assert _count(runtime.storage, "telemetry_facts", "kept") == 1


@pytest.mark.usefixtures("small_batches")
async def test_a_purge_cut_short_is_finished_at_the_next_start(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path, telemetry_enabled=True)
    add_session(runtime, "gone", status=SessionStatus.EXITED)
    _fill(runtime.storage, "gone")
    runtime.attachments.save(
        "gone", data=b"x", filename="f.txt", content_type="text/plain"
    )
    uploads = runtime.settings.attachments_dir / "gone"
    stopping = threading.Event()
    stopping.set()

    runtime.storage.delete_session_record("gone")
    runtime.storage.purge_session_data("gone", stopping)

    assert runtime.storage.sessions_to_purge() == ["gone"]
    assert _count(runtime.storage, "events", "gone") == 5

    restarted = make_runtime(tmp_path, telemetry_enabled=True)
    async with started(restarted):
        await until(lambda: restarted.storage.sessions_to_purge() == [])
        assert _count(restarted.storage, "events", "gone") == 0
        assert _count(restarted.storage, "telemetry_facts", "gone") == 0
        assert not uploads.exists()


@pytest.mark.usefixtures("small_batches")
def test_a_purge_stopped_among_the_telemetry_stays_listed(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path, telemetry_enabled=True)
    add_session(runtime, "gone", status=SessionStatus.EXITED)
    # Fewer events than a batch, so the stop is first seen among the facts.
    _fill(runtime.storage, "gone", count=2)
    stopping = threading.Event()
    stopping.set()

    runtime.storage.delete_session_record("gone")
    runtime.storage.purge_session_data("gone", stopping)

    assert _count(runtime.storage, "events", "gone") == 0
    assert _count(runtime.storage, "telemetry_facts", "gone") > 0
    assert runtime.storage.sessions_to_purge() == ["gone"]


def _lock_is_free(storage: Storage) -> bool:
    """Whether another thread can take the storage lock, which is reentrant."""

    def take() -> bool:
        if not storage._lock.acquire(blocking=False):
            return False
        storage._lock.release()
        return True

    with ThreadPoolExecutor(max_workers=1) as other:
        return other.submit(take).result()


def test_events_are_purged_a_batch_at_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("waypoint.storage._PURGE_EVENT_BATCH", 2)
    storage = Storage(tmp_path / "waypoint.db")
    _fill(storage, "gone", count=5)
    storage.delete_session_record("gone")
    free_between: list[bool] = []

    class StopAfterTwoBatches(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            free_between.append(_lock_is_free(storage))
            return len(free_between) == 2

    storage.purge_session_data("gone", StopAfterTwoBatches())

    assert free_between == [True, True]
    assert _count(storage, "events", "gone") == 1
    assert storage.sessions_to_purge() == ["gone"]


def test_a_purge_frees_the_storage_lock_between_days(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path, telemetry_enabled=True)
    storage = runtime.storage
    add_session(runtime, "gone", status=SessionStatus.EXITED)
    _fill(storage, "gone")
    free_after_day: list[bool] = []

    def go_on() -> bool:
        free_after_day.append(_lock_is_free(storage))
        return True

    assert storage.telemetry.delete_session("gone", go_on)

    # The session's facts are on three days.
    assert free_after_day == [True, True, True]


async def test_a_transcript_loads_while_every_default_thread_is_held(
    tmp_path: Path,
) -> None:
    runtime = make_runtime(tmp_path)
    add_session(runtime, "s1")
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
    release = threading.Event()
    # As a streaming turn holds one until it ends.
    held = loop.run_in_executor(None, release.wait, 10)

    try:
        async with asyncio.timeout(5):
            await runtime.session_events("s1")
            await runtime.session_events_page("s1", message_limit=10)
    finally:
        release.set()
        await held


async def _answered_with_the_loop_free(
    monkeypatch: pytest.MonkeyPatch,
    target: object,
    name: str,
    request: Callable[[], Awaitable[Any]],
) -> Any:
    """What ``request`` answers, its call of ``target.name`` held until the loop
    releases it."""
    entered, release = threading.Event(), threading.Event()
    released: list[bool] = []
    call = getattr(target, name)

    def held(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        # A read made on the loop keeps the test from releasing it in time.
        released.append(release.wait(5))
        return call(*args, **kwargs)

    monkeypatch.setattr(target, name, held)
    answer = asyncio.ensure_future(request())
    await until(entered.is_set)
    release.set()
    result = await asyncio.wait_for(answer, 5)
    assert released == [True]
    return result


@pytest.mark.parametrize("read", ["list_events", "list_events_by_message_count"])
async def test_a_stored_conversation_is_read_with_the_loop_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read: str
) -> None:
    runtime = make_runtime(tmp_path)
    add_session(runtime, "s1")
    requests: dict[str, Callable[[], Awaitable[Any]]] = {
        "list_events": lambda: runtime.session_events("s1"),
        "list_events_by_message_count": lambda: runtime.session_events_page(
            "s1", message_limit=10
        ),
    }

    await _answered_with_the_loop_free(monkeypatch, Storage, read, requests[read])


@pytest.mark.parametrize("query", [{"messages": 10}, {"cursor": 0}])
async def test_a_stored_conversation_is_encoded_with_the_loop_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, query: dict[str, int]
) -> None:
    app = create_app(Settings(data_dir=tmp_path / "data"))
    add_session(app.state.context.runtime, "s1")
    token = app.state.context.tokens.issue().token
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await _answered_with_the_loop_free(
            monkeypatch,
            api,
            "JSONResponse",
            lambda: client.get(
                "/api/sessions/s1/events",
                params=query,
                headers={"Authorization": f"Bearer {token}"},
            ),
        )

    assert response.status_code == 200


async def test_the_telemetry_overview_is_built_with_the_loop_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(Settings(data_dir=tmp_path / "data", telemetry_enabled=True))
    token = app.state.context.tokens.issue().token
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await _answered_with_the_loop_free(
            monkeypatch,
            telemetry_aggregate,
            "build_overview",
            lambda: client.get(
                "/api/telemetry/overview", headers={"Authorization": f"Bearer {token}"}
            ),
        )

    assert response.status_code == 200


async def test_deleting_a_session_leaves_the_loop_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    add_session(runtime, "s1", status=SessionStatus.EXITED)
    set_column(runtime, "s1", "worktree_path", str(tmp_path / "tree"))
    entered: list[str] = []
    released: list[bool] = []
    gates = {name: threading.Event() for name in ("worktree", "uploads", "purge")}

    def held(name: str) -> None:
        entered.append(name)
        # A call made on the loop keeps the test from releasing it in time.
        released.append(gates[name].wait(5))

    monkeypatch.setattr(
        "waypoint.runtime.remove_worktree", lambda *_, **__: held("worktree")
    )
    monkeypatch.setattr(runtime.attachments, "discard", lambda _: held("uploads"))
    monkeypatch.setattr(runtime.storage, "purge_session_data", lambda *_: held("purge"))

    delete = asyncio.create_task(runtime.delete("s1"))
    for name, gate in gates.items():
        await until(partial(entered.__contains__, name))
        gate.set()
    await asyncio.wait_for(delete, 5)

    assert released == [True, True, True]


@contextmanager
def _lock_held(storage: Storage) -> Iterator[None]:
    """Hold the writer's lock from another thread."""
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with storage._lock:
            held.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    held.wait(5)
    try:
        yield
    finally:
        release.set()
        holder.join()


def test_long_reads_take_no_lock_of_the_writer_s(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    add_session(runtime, "s1")
    storage = runtime.storage
    _fill(storage, "s1", count=3)
    # The first tail page records the session's todo pointer, which writes.
    storage.latest_todo_event("s1")
    read: list[Any] = []

    def read_everything() -> None:
        read.append(storage.events_window("s1", message_limit=2, before_sequence=None))
        read.append(
            storage.read_beside_writes(lambda view: view.list_events("s1", None))
        )

    with _lock_held(storage):
        reader = threading.Thread(target=read_everything)
        reader.start()
        reader.join(5)
        assert not reader.is_alive()

    window, events = read
    assert [event.text for event in window.events] == ["message 1", "message 2"]
    assert window.has_more and window.latest_todo is None
    assert len(events) == 3


def test_a_read_beside_writes_cannot_write(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    add_session(runtime, "s1")

    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        runtime.storage.read_beside_writes(
            lambda view: view.delete_session_record("s1")
        )

    assert runtime.storage.get_session("s1") is not None


async def test_a_shutdown_stops_the_purge_between_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    purged: list[str] = []

    def purge(session_id: str) -> None:
        purged.append(session_id)
        runtime._purge_stop.set()

    monkeypatch.setattr(runtime, "_purge_leftovers", purge)

    await runtime._purge_deleted_sessions(["s1", "s2"])

    assert purged == ["s1"]
