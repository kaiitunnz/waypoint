"""The ``waypoint maintenance clean-history`` command."""

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import click
import httpx
import pytest
from typer.testing import CliRunner

from history_data import BROKEN, claude_result, old_history
from item_stream_harness import seed_session
from waypoint.api import create_app
from waypoint.cli import _vacuum_advice, app
from waypoint.settings import Settings, load_settings
from waypoint.storage import Storage
from waypoint.tool_pictures import KEEPS_TOOL_PICTURES_HEALTH_KEY

runner = CliRunner()


def _config(tmp_path: Path) -> Path:
    cfg = tmp_path / "waypoint.yaml"
    cfg.write_text(f"data_dir: {tmp_path / 'data'}\n", encoding="utf-8")
    return cfg


def _database(tmp_path: Path) -> Path:
    return tmp_path / "data" / "waypoint.db"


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


def _history(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    storage = Storage(_database(tmp_path))
    old_history(storage, big="QUFB" * 100)
    storage.close()


def _run(tmp_path: Path, *args: str) -> Any:
    return runner.invoke(
        app,
        ["--config", str(_config(tmp_path)), "maintenance", "clean-history", *args],
        catch_exceptions=False,
        env={"COLUMNS": "200"},
    )


def test_a_dry_run_says_what_it_would_free_and_the_next_step(tmp_path: Path) -> None:
    _history(tmp_path)
    content = _database(tmp_path).read_bytes()

    result = _run(tmp_path)

    assert result.exit_code == 0, result.output
    assert _database(tmp_path).read_bytes() == content
    assert "Superseded turn diff notes: 4 to remove and 4 to rewrite" in result.output
    assert "Pictures in old events: " in result.output
    assert "1 of the notes that stay would keep a copy of content" in result.output
    assert "codex-live: 1 notes to remove, 1 to rewrite" in result.output
    assert "events to lose their pictures" in result.output
    # Free space rounds up, so a small database is never said to need none.
    assert "0.0 GB" not in result.output
    assert "Dry run: nothing was changed. Run with --yes to clean." in result.output
    assert "`waypoint maintenance vacuum`" in result.output
    assert "GB free" in result.output


def test_the_vacuum_is_told_twice_the_cleaned_size_for_each_of_its_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SQLITE_TMPDIR", str(tmp_path))
    database = tmp_path / "waypoint.db"
    together = _vacuum_advice(database, 1_000_000_000)
    elsewhere = MagicMock(spec=Path)
    elsewhere.stat.return_value.st_dev = -1
    monkeypatch.setattr("waypoint.cli._sqlite_temp_dir", lambda: elsewhere)

    apart = _vacuum_advice(database, 1_000_000_000)

    assert "up to 4.0 GB free on the disk that holds" in together
    assert "up to 2.0 GB free beside the database" in apart


def test_the_vacuum_advice_follows_a_linked_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk, data = tmp_path / "disk", tmp_path / "data"
    disk.mkdir()
    data.mkdir()
    (disk / "waypoint.db").touch()
    (data / "waypoint.db").symlink_to(disk / "waypoint.db")
    elsewhere = MagicMock(spec=Path)
    elsewhere.stat.return_value.st_dev = -1
    monkeypatch.setattr("waypoint.cli._sqlite_temp_dir", lambda: elsewhere)

    advice = _vacuum_advice(data / "waypoint.db", 1_000_000_000)

    assert f"beside the database in {disk.resolve()}," in advice


def _has_index(tmp_path: Path, name: str) -> bool:
    with closing(sqlite3.connect(_database(tmp_path))) as connection:
        query = "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?"
        return connection.execute(query, (name,)).fetchone() is not None


def test_a_dry_run_migrates_nothing(tmp_path: Path) -> None:
    _history(tmp_path)
    with closing(sqlite3.connect(_database(tmp_path))) as connection:
        connection.execute("DROP INDEX idx_events_tool_name")
        connection.commit()

    result = _run(tmp_path)

    assert result.exit_code == 0, result.output
    assert not _has_index(tmp_path, "idx_events_tool_name")
    # Opening the database to write it would have.
    Storage(_database(tmp_path)).close()
    assert _has_index(tmp_path, "idx_events_tool_name")


def test_a_cleaned_history_has_nothing_left_to_offer(tmp_path: Path) -> None:
    _history(tmp_path)

    first = _run(tmp_path, "--yes")
    second = _run(tmp_path, "--yes")
    dry = _run(tmp_path)

    assert first.exit_code == 0, first.output
    assert "Superseded turn diff notes: 4 removed and 4 rewritten" in first.output
    assert "Superseded" not in second.output
    # A run that confirms ends with the vacuum step, whatever it found.
    assert "`waypoint maintenance vacuum`" in second.output
    assert "Events that keep their pictures: " in dry.output
    assert "Dry run: nothing was changed." in dry.output
    assert "--yes" not in dry.output and "vacuum" not in dry.output


def test_only_sessions_with_pictures_to_take_out_are_counted(tmp_path: Path) -> None:
    _history(tmp_path)
    storage = Storage(_database(tmp_path))
    seed_session(storage, "only-broken", backend="claude_code")
    claude_result(storage, "only-broken", "broken", [BROKEN])
    storage.close()

    result = _run(tmp_path)

    assert "only-broken: 1 events keep their pictures" in result.output
    assert "Pictures in old events: 9 events in 3 sessions" in result.output


def test_session_limits_the_run_and_an_unknown_one_is_refused(tmp_path: Path) -> None:
    _history(tmp_path)

    one = _run(tmp_path, "--session", "claude")
    unknown = _run(tmp_path, "--session", "nope")

    assert "claude: " in one.output and "codex-done: " not in one.output
    assert unknown.exit_code != 0
    # CI colours usage errors, which splits words apart.
    assert "No session nope" in click.unstyle(unknown.output)


def test_apply_runs_only_beside_a_server_that_serves_cleaned_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _history(tmp_path)
    content = _database(tmp_path).read_bytes()
    health: dict[str, Any] = {"status": "ok"}
    monkeypatch.setattr(
        "waypoint.cli.httpx.get",
        lambda *_a, **_k: httpx.Response(200, json=health),
    )

    old = _run(tmp_path, "--yes")

    assert old.exit_code == 1
    assert "Restart it on this version" in old.output
    assert _database(tmp_path).read_bytes() == content
    health[KEEPS_TOOL_PICTURES_HEALTH_KEY] = True
    assert _run(tmp_path, "--yes").exit_code == 0


def test_no_database_is_an_error_not_a_new_one(tmp_path: Path) -> None:
    result = _run(tmp_path)

    assert result.exit_code == 1
    assert "No database at" in result.output
    assert not _database(tmp_path).exists()


async def test_the_server_says_it_serves_cleaned_rows(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    transport = httpx.ASGITransport(app=create_app(settings))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        body = (await client.get("/health")).json()

    assert body[KEEPS_TOOL_PICTURES_HEALTH_KEY] is True
