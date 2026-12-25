import json
import os
from pathlib import Path
from typing import cast

import click
import pytest
import typer
from process_helpers import (
    exit_without_reaping,
    has_exited,
    held_group,
    linux_only,
    record_another_process,
)
from typer.testing import CliRunner

from waypointctl import cli, client
from waypointctl.cli import app
from waypointctl.paths import pid_file_for, waypoint_pid_path

runner = CliRunner()


def test_help_command_dumps_full_surface() -> None:
    result = runner.invoke(app, ["help"])
    assert result.exit_code == 0
    for command in ("daemon start", "skills install", "tailscale up"):
        assert command in result.stdout
    assert "--skill-dir" in result.stdout


def test_help_json_is_structured() -> None:
    result = runner.invoke(app, ["help", "--json"])
    assert result.exit_code == 0
    commands = json.loads(result.stdout)
    by_path = {entry["command"]: entry for entry in commands}
    install = by_path["skills install"]
    skill_dir = next(o for o in install["options"] if "--skill-dir" in o["flags"])
    assert skill_dir["required"] is False
    assert skill_dir["type"] in {"str", "list[str]"}


def _walk_leaf_paths(group: click.Group, prefix: str) -> list[str]:
    paths: list[str] = []
    for name, cmd in group.commands.items():
        if cmd.hidden:
            continue
        path = f"{prefix} {name}".strip()
        if isinstance(getattr(cmd, "commands", None), dict):
            paths.extend(_walk_leaf_paths(cast(click.Group, cmd), path))
        else:
            paths.append(path)
    return paths


def test_help_covers_every_leaf_command() -> None:
    result = runner.invoke(app, ["help", "--json"])
    assert result.exit_code == 0
    dumped = {entry["command"] for entry in json.loads(result.stdout)}
    root = cast(click.Group, typer.main.get_command(app))
    expected = set(_walk_leaf_paths(root, ""))
    assert expected <= dumped


@pytest.fixture
def cli_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("WAYPOINTCTL_STATE_DIR", str(state))
    home = tmp_path / "repo"
    for sub in ("backend", "frontend", "scripts"):
        (home / sub).mkdir(parents=True)
    return home


def _record_pid(name: str, pid: int) -> None:
    path = pid_file_for(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{pid}\n")


def _record_daemon_pid(pid: int) -> None:
    path = waypoint_pid_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{pid}\n")


@pytest.mark.parametrize("target", ["frontend", "frontend-preview", "all"])
def test_restart_refuses_from_inside_the_preview_process_tree(
    cli_home: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    monkeypatch.setenv("WAYPOINT_STACK_FRONTEND_PREVIEW_PORT", "3999")
    _record_pid("frontend-preview", os.getppid())

    result = runner.invoke(app, ["--home", str(cli_home), "restart", target])

    assert result.exit_code == 1
    assert "refusing to restart frontend-preview" in result.output


def test_restart_backend_ignores_the_preview_process_tree(
    cli_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_STACK_FRONTEND_PREVIEW_PORT", "3999")
    _record_pid("frontend-preview", os.getppid())

    monkeypatch.setattr(cli, "_run_control_command", lambda *_a, **_kw: None)
    result = runner.invoke(app, ["--home", str(cli_home), "restart", "backend"])

    assert result.exit_code == 0


@pytest.mark.parametrize(
    "command", [["status"], ["daemon", "start"], ["daemon", "restart"]]
)
def test_invalid_configuration_is_rejected_before_a_daemon_is_spawned(
    cli_home: Path, monkeypatch: pytest.MonkeyPatch, command: list[str]
) -> None:
    monkeypatch.setenv("WAYPOINTCTL_DAEMON", "1")
    monkeypatch.setenv("WAYPOINT_STACK_FRONTEND", "v3")
    spawned: list[Path] = []
    monkeypatch.setattr(cli, "ensure_daemon", lambda home: spawned.append(home))

    result = runner.invoke(app, ["--home", str(cli_home), *command])

    assert result.exit_code == 2
    assert "invalid stack configuration" in result.output
    assert spawned == []


def test_daemon_restart_with_a_bad_configuration_leaves_the_daemon_alone(
    cli_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_STACK_FRONTEND", "v3")
    _record_daemon_pid(os.getpid())
    signalled: list[int] = []
    monkeypatch.setattr(cli.os, "kill", lambda pid, _sig: signalled.append(pid))

    result = runner.invoke(app, ["--home", str(cli_home), "daemon", "restart"])

    assert result.exit_code == 2
    assert signalled == []


def test_invalid_stack_configuration_is_reported_in_one_line(
    cli_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAYPOINT_STACK_FRONTEND", "v3")

    result = runner.invoke(app, ["--home", str(cli_home), "status"])

    assert result.exit_code == 2
    assert "invalid stack configuration" in result.output
    assert "WAYPOINT_STACK_FRONTEND" in result.output
    assert "Traceback" not in result.output


@linux_only
def test_an_exited_daemon_reads_as_gone_whatever_it_left_running(
    cli_home: Path,
) -> None:
    with held_group("sleeper") as (daemon, _member):
        _record_daemon_pid(daemon)
        exit_without_reaping(daemon)

        assert cli._daemon_gone(cli_home)
        result = runner.invoke(app, ["--home", str(cli_home), "daemon", "status"])

    assert "waypointd: stopped" in result.output


@linux_only
@pytest.mark.parametrize(
    ("command", "output"),
    [
        ("status", "waypointd: stopped"),
        ("stop", "waypointd not running"),
        ("restart", "waypointd restarted"),
    ],
)
def test_another_process_on_the_daemons_pid_is_left_alone(
    cli_home: Path, monkeypatch: pytest.MonkeyPatch, command: str, output: str
) -> None:
    started: list[Path] = []
    monkeypatch.setattr(client, "start_daemon", started.append)
    monkeypatch.setattr(client, "daemon_available", lambda _home=None: bool(started))

    with held_group("sleeper") as group:
        record_another_process(waypoint_pid_path(), group[0])
        result = runner.invoke(app, ["--home", str(cli_home), "daemon", command])

        assert result.exit_code == 0, result.output
        assert output in result.output
        assert not any(has_exited(pid) for pid in group)
    assert len(started) == (1 if command == "restart" else 0)
    identity = waypoint_pid_path().with_suffix(".identity")
    assert identity.exists() == (command != "stop")
