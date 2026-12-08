from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from waypoint.api import create_app
from waypoint.backends.registry import get_registry
from waypoint.cli import app
from waypoint.item_streams import MERGES_ITEMS_HEALTH_KEY, merge_stored_items
from waypoint.schemas import (
    EventKind,
    EventRecord,
    SessionRecord,
    SessionSource,
    SessionStatus,
)
from waypoint.settings import Settings, load_settings
from waypoint.storage import Storage

runner = CliRunner()
NOW = datetime(2026, 1, 1, tzinfo=UTC)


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


def _seed(storage: Storage, session_id: str, status: SessionStatus) -> None:
    storage.create_session(
        SessionRecord(
            id=session_id,
            backend="codex",
            source=SessionSource.MANAGED,
            title=session_id,
            cwd="/tmp",
            status=status,
            created_at=NOW,
            updated_at=NOW,
            last_event_at=NOW,
            raw_log_path="/tmp/raw.log",
            structured_log_path="/tmp/events.jsonl",
        )
    )


def _append(
    storage: Storage,
    session_id: str,
    kind: EventKind,
    text: str,
    metadata: dict[str, Any],
) -> None:
    session = storage.get_session(session_id)
    assert session is not None
    storage.append_event(
        EventRecord(
            session_id=session_id,
            ts=NOW,
            kind=kind,
            text=text,
            metadata={**metadata, "status": session.status},
            sequence=storage.next_sequence(session_id),
        )
    )


def _reply(storage: Storage, session_id: str, item_id: str, turn: str) -> None:
    for piece in ("one ", "two ", "three"):
        _append(
            storage,
            session_id,
            EventKind.AGENT_OUTPUT,
            piece,
            {
                "method": "item/agentMessage/delta",
                "item_id": item_id,
                "payload": {"turnId": turn},
            },
        )


def _history(tmp_path: Path) -> None:
    """An ended session with two replies, and a running one whose second reply
    is still streaming."""
    (tmp_path / "data").mkdir()
    storage = Storage(_database(tmp_path))
    _seed(storage, "ended", SessionStatus.EXITED)
    _reply(storage, "ended", "first", "t1")
    _reply(storage, "ended", "second", "t1")
    _seed(storage, "live", SessionStatus.RUNNING)
    _reply(storage, "live", "done", "t1")
    _append(
        storage,
        "live",
        EventKind.SYSTEM_NOTE,
        "Turn completed",
        {"method": "turn/completed", "payload": {"turn": {"id": "t1"}}},
    )
    _append(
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
    assert "latest task list of: 2" in output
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
    assert "latest task list of: 0" in again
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


@pytest.mark.asyncio
async def test_the_server_says_it_merges(tmp_path: Path) -> None:
    transport = httpx.ASGITransport(
        app=create_app(Settings(data_dir=tmp_path / "data"))
    )
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")

    assert response.json()[MERGES_ITEMS_HEALTH_KEY] is True
