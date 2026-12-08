from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from item_stream_harness import (
    AGENT_DELTA,
    append_event,
    codex_metadata,
    seed_session,
)
from waypoint.api import create_app
from waypoint.backends.registry import get_registry
from waypoint.cli import _database_in_use, app
from waypoint.item_streams import MERGES_ITEMS_HEALTH_KEY, merge_stored_items
from waypoint.schemas import EventKind, SessionStatus
from waypoint.settings import Settings, load_settings
from waypoint.storage import LockBudget, Storage

runner = CliRunner()


@pytest.fixture(autouse=True)
def only_the_test_database(tmp_path: Path) -> None:
    # The command rewrites whatever database the settings resolve to.
    resolved = load_settings(_config(tmp_path)).database_path
    assert resolved.is_relative_to(tmp_path), resolved


@pytest.fixture(autouse=True)
def no_server(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise httpx.ConnectError("no server")

    monkeypatch.setattr("waypoint.cli.httpx.get", refuse)


def _config(tmp_path: Path) -> Path:
    cfg = tmp_path / "waypoint.yaml"
    cfg.write_text(f"data_dir: {tmp_path / 'data'}\n", encoding="utf-8")
    return cfg


def _database(tmp_path: Path) -> Path:
    return tmp_path / "data" / "waypoint.db"


def _reply(storage: Storage, session_id: str, item_id: str, turn: str) -> None:
    for piece in ("one ", "two ", "three"):
        append_event(
            storage,
            session_id,
            EventKind.AGENT_OUTPUT,
            piece,
            codex_metadata(AGENT_DELTA, item_id, turn),
        )


def _history(tmp_path: Path) -> None:
    """An ended session with two replies, and a running one whose second reply
    is still streaming."""
    (tmp_path / "data").mkdir()
    storage = Storage(_database(tmp_path))
    seed_session(storage, "ended", SessionStatus.EXITED)
    _reply(storage, "ended", "first", "t1")
    _reply(storage, "ended", "second", "t1")
    seed_session(storage, "live", SessionStatus.RUNNING)
    _reply(storage, "live", "done", "t1")
    append_event(
        storage,
        "live",
        EventKind.SYSTEM_NOTE,
        "Turn completed",
        codex_metadata("turn/completed", turn="t1"),
    )
    append_event(
        storage,
        "live",
        EventKind.TOOL_RESULT,
        "list",
        {"item_type": "todo_list", "item_id": "t2"},
    )
    _reply(storage, "live", "running", "t2")
    # As a database written before the pointer column.
    storage.connection.execute("UPDATE sessions SET latest_todo_event_id = NULL")
    storage.connection.commit()
    storage.close()


def _texts(tmp_path: Path, session_id: str) -> list[str]:
    storage = Storage(_database(tmp_path))
    try:
        return [event.text for event in storage.list_events(session_id)]
    finally:
        storage.close()


def _run(tmp_path: Path, *args: str) -> str:
    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "maintenance",
            "merge-streamed-events",
            *args,
        ],
    )
    assert result.exit_code == 0, result.output
    return result.output


MERGED_LIVE = ["one two three", "Turn completed", "list", "one ", "two ", "three"]


def test_dry_run_reports_and_writes_nothing(tmp_path: Path) -> None:
    _history(tmp_path)

    output = _run(tmp_path)

    assert "2 sessions: 3 items, 9 events -> 3" in output
    assert "to search for a task list: 2" in output
    assert "Dry run" in output
    assert len(_texts(tmp_path, "ended")) == 6
    assert len(_texts(tmp_path, "live")) == 8
    storage = Storage(_database(tmp_path))
    assert sorted(storage.sessions_without_todo_pointer()) == ["ended", "live"]
    storage.close()


def test_apply_merges_finished_items_once(tmp_path: Path) -> None:
    _history(tmp_path)

    output = _run(tmp_path, "--yes")

    assert "2 sessions: 3 items, 9 events -> 3" in output
    assert _texts(tmp_path, "ended") == ["one two three", "one two three"]
    assert _texts(tmp_path, "live") == MERGED_LIVE
    storage = Storage(_database(tmp_path))
    assert storage.sessions_without_todo_pointer() == []
    todo = storage.latest_todo_event("live")
    assert todo is not None and todo.text == "list"
    storage.close()

    again = _run(tmp_path, "--yes")

    assert "0 sessions: 0 items" in again
    assert "searched for a task list: 0" in again
    assert _texts(tmp_path, "live") == MERGED_LIVE


def test_session_option_limits_the_run(tmp_path: Path) -> None:
    _history(tmp_path)

    _run(tmp_path, "--yes", "--session", "live")

    assert len(_texts(tmp_path, "ended")) == 6
    assert _texts(tmp_path, "live") == MERGED_LIVE


def test_stopped_run_finishes_when_run_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _history(tmp_path)
    storage = Storage(_database(tmp_path))
    original = storage._write_merge
    written: list[str] = []

    def stop_in_the_second(session_id: str, merge: Any) -> None:
        original(session_id, merge)
        written.append(session_id)
        if len(written) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(storage, "_write_merge", stop_in_the_second)
    with pytest.raises(KeyboardInterrupt):
        merge_stored_items(
            storage,
            get_registry(),
            apply=True,
            session_ids={"ended"},
            batch_rows=1,
            pause_seconds=0,
        )
    # The first batch is in; the one stopped part way left nothing behind.
    assert [event.text for event in storage.list_events("ended")] == [
        "one two three",
        "one ",
        "two ",
        "three",
    ]
    monkeypatch.setattr(storage, "_write_merge", original)

    report = merge_stored_items(storage, get_registry(), apply=True, pause_seconds=0)

    assert report.stats.items == 2
    storage.close()
    assert _texts(tmp_path, "ended") == ["one two three", "one two three"]
    assert _texts(tmp_path, "live") == MERGED_LIVE


def test_session_resumed_during_the_walk_keeps_its_open_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _history(tmp_path)
    storage = Storage(_database(tmp_path))
    walk = storage.event_marks_page

    def resume_and_walk(*args: Any) -> Any:
        storage.update_session("ended", status=SessionStatus.RUNNING)
        return walk(*args)

    monkeypatch.setattr(storage, "event_marks_page", resume_and_walk)

    report = merge_stored_items(
        storage, get_registry(), apply=True, session_ids={"ended"}, pause_seconds=0
    )

    assert report.stats.items == 0
    assert len(storage.list_events("ended")) == 6
    storage.close()


def test_unknown_session_is_refused(tmp_path: Path) -> None:
    _history(tmp_path)
    args = ["--config", str(_config(tmp_path)), "maintenance", "merge-streamed-events"]

    result = runner.invoke(app, [*args, "--yes", "--session", "nope"])

    assert result.exit_code == 2
    assert "nope" in result.output
    assert len(_texts(tmp_path, "ended")) == 6


def test_apply_runs_only_beside_a_server_that_merges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _history(tmp_path)
    health: dict[str, Any] = {"status": "ok"}
    answers = True

    def get(url: str, **_kwargs: Any) -> httpx.Response:
        if not answers:
            raise httpx.ReadTimeout("busy")
        return httpx.Response(200, json=health)

    monkeypatch.setattr("waypoint.cli.httpx.get", get)
    args = [
        "--config",
        str(_config(tmp_path)),
        "maintenance",
        "merge-streamed-events",
        "--yes",
    ]

    older = runner.invoke(app, args)
    answers = False
    silent = runner.invoke(app, args)

    for refused in (older, silent):
        assert refused.exit_code == 1
        assert "Cannot confirm" in refused.output
    assert len(_texts(tmp_path, "ended")) == 6

    answers = True
    health[MERGES_ITEMS_HEALTH_KEY] = True
    assert runner.invoke(app, args).exit_code == 0
    assert len(_texts(tmp_path, "ended")) == 2


def _tiny_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("waypoint.cli.MERGE_LOCK_BUDGET", LockBudget(99, 1, 99))


def _server_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "waypoint.cli.httpx.get",
        lambda *_a, **_k: httpx.Response(200, json={MERGES_ITEMS_HEALTH_KEY: True}),
    )


def test_beside_a_server_an_item_over_the_lock_budget_is_deferred(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _history(tmp_path)
    _tiny_budget(monkeypatch)
    _server_answers(monkeypatch)

    output = _run(tmp_path, "--yes")

    assert "3 deferred" in output
    assert "3 items were deferred" in output
    assert "--yes --server-stopped" in output
    assert len(_texts(tmp_path, "ended")) == 6


def test_the_budget_holds_whenever_a_server_might_be_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Nothing answers at the configured address, as when the server was given its
    # port through its own environment.
    _history(tmp_path)
    _tiny_budget(monkeypatch)

    output = _run(tmp_path, "--yes")

    assert "3 items were deferred" in output
    assert len(_texts(tmp_path, "ended")) == 6


def test_a_dry_run_says_what_a_server_would_have_deferred(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _history(tmp_path)
    _tiny_budget(monkeypatch)

    output = _run(tmp_path)

    assert "3 items would be deferred" in output
    assert len(_texts(tmp_path, "ended")) == 6


def test_a_stopped_server_lifts_the_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _history(tmp_path)
    _tiny_budget(monkeypatch)

    output = _run(tmp_path, "--yes", "--server-stopped")

    assert "deferred" not in output
    assert len(_texts(tmp_path, "ended")) == 2


@pytest.mark.parametrize("who", ["a server answers", "the database is open"])
def test_the_budget_is_only_lifted_when_nothing_is_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, who: str
) -> None:
    _history(tmp_path)
    if who == "a server answers":
        _server_answers(monkeypatch)
    else:
        monkeypatch.setattr("waypoint.cli._database_in_use", lambda _s: True)

    result = runner.invoke(
        app,
        [
            "--config",
            str(_config(tmp_path)),
            "maintenance",
            "merge-streamed-events",
            "--yes",
            "--server-stopped",
        ],
    )

    assert result.exit_code == 1
    assert "Stop the server before using --server-stopped" in " ".join(
        result.output.split()
    )
    assert len(_texts(tmp_path, "ended")) == 6


def test_a_database_open_elsewhere_is_in_use(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    settings = load_settings(_config(tmp_path))
    assert not _database_in_use(settings)
    storage = Storage(settings.database_path)

    assert _database_in_use(settings)

    storage.close()
    assert not _database_in_use(settings)


def test_a_dry_run_does_not_ask_the_server_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _history(tmp_path)
    monkeypatch.setattr(
        "waypoint.cli.httpx.get",
        lambda *_a, **_k: pytest.fail("a dry run probed the server"),
    )

    _run(tmp_path)


@pytest.mark.asyncio
async def test_the_server_says_it_merges(tmp_path: Path) -> None:
    transport = httpx.ASGITransport(
        app=create_app(Settings(data_dir=tmp_path / "data"))
    )
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")

    assert response.json()[MERGES_ITEMS_HEALTH_KEY] is True
