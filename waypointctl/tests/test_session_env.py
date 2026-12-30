"""A daemon started or restarted from inside an agent session gets none of the
session's variables, and keeps the person's password."""

import os
import re
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from daemon_harness import (
    DAEMON_START_TIMEOUT,
    make_home,
    reap_remaining,
    spawn_daemon,
    terminate,
)
from process_helpers import wait_until
from typer.testing import CliRunner

from waypointctl.cli import app
from waypointctl.client import daemon_available, daemon_instance
from waypointctl.daemon import _is_unreaped_child
from waypointctl.paths import pid_file_for, waypoint_pid_path
from waypointctl.process import is_pid_running, is_service_running, read_pid_file
from waypointctl.session_env import SESSION_VARIABLES, password_configured

_SESSION = {
    "WAYPOINT_SESSION_ID": "made-up",
    "CLAUDECODE": "1",
    "OPENCODE_SESSION_ID": "made-up",
    "TMUX": "/tmp/made-up,1,0",
    "VIRTUAL_ENV": "/tmp/made-up-venv",
}

_linux_only = pytest.mark.skipif(
    sys.platform != "linux", reason="needs /proc or os.waitid"
)


def _environ_of(pid: int) -> dict[str, str]:
    raw = Path(f"/proc/{pid}/environ").read_bytes().decode()
    return dict(entry.split("=", 1) for entry in raw.split("\0") if "=" in entry)


def _restart(home: Path, env: dict[str, str]) -> tuple[int, str]:
    result = CliRunner().invoke(
        app, ["--home", str(home), "daemon", "restart"], env=env
    )
    return result.exit_code, result.output


def _stop(home: Path) -> None:
    CliRunner().invoke(app, ["--home", str(home), "daemon", "stop"])


@_linux_only
def test_a_restart_from_a_session_re_executes_the_daemon(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = make_home(state_dir)
    monkeypatch.setenv("OWN_SHELL_EXPORT", "kept")
    # A daemon that was itself started from a session.
    monkeypatch.setenv("TMUX_PANE", "%9")
    proc = spawn_daemon(home)
    try:
        assert wait_until(daemon_available, timeout=DAEMON_START_TIMEOUT)
        monkeypatch.delenv("OWN_SHELL_EXPORT")
        monkeypatch.delenv("TMUX_PANE")
        before = read_pid_file(waypoint_pid_path()), daemon_instance(home)

        code, output = _restart(home, _SESSION)

        assert code == 0, output
        assert "kept the environment it was started with" in output
        assert read_pid_file(waypoint_pid_path()) == before[0]
        assert daemon_instance(home) not in (None, before[1])
        env = _environ_of(proc.pid)
        assert env["OWN_SHELL_EXPORT"] == "kept"
        assert not {*_SESSION, "TMUX_PANE"} & set(env)
    finally:
        _stop(home)
        terminate(proc)
        reap_remaining()


def test_a_restart_that_cannot_re_execute_needs_a_password(state_dir: Path) -> None:
    home = make_home(state_dir)

    code, output = _restart(home, _SESSION)

    assert code == 1
    assert "no password is configured" in output
    assert not daemon_available(home)


@_linux_only
def test_a_daemon_started_from_a_session_gets_none_of_its_variables(
    state_dir: Path,
) -> None:
    home = make_home(state_dir)
    (home / ".env").write_text("WAYPOINT_PASSWORD=made-up\n")
    try:
        code, output = _restart(home, _SESSION)

        assert code == 0, output
        assert "not passing this session's variables on: CLAUDECODE, " in output
        assert "made-up" not in output
        pid = read_pid_file(waypoint_pid_path())
        assert pid is not None
        assert not set(_SESSION) & set(_environ_of(pid))
    finally:
        _stop(home)
        reap_remaining()


def test_a_daemon_too_old_to_re_execute_is_left_running_without_a_password(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = make_home(state_dir)
    proc = spawn_daemon(home)
    try:
        assert wait_until(daemon_available, timeout=DAEMON_START_TIMEOUT)
        monkeypatch.setattr("waypointctl.cli.daemon_instance", lambda _home: None)

        code, output = _restart(home, _SESSION)

        assert code == 1
        assert "not restarting waypointd: no password is configured" in output
        assert read_pid_file(waypoint_pid_path()) == proc.pid
        assert daemon_available(home)
    finally:
        _stop(home)
        terminate(proc)


@pytest.mark.parametrize("command", ["start", "restart"])
def test_a_backend_is_not_begun_from_a_session_without_a_password(
    state_dir: Path, command: str
) -> None:
    home = make_home(state_dir)

    result = CliRunner().invoke(
        app, ["--home", str(home), command, "backend"], env=_SESSION
    )

    assert result.exit_code == 1, result.output
    assert f"not running {command}: no password is configured" in result.output


def test_a_start_from_a_session_that_begins_no_backend_is_not_refused(
    state_dir: Path,
) -> None:
    home = make_home(state_dir)
    pid_file_for("backend").parent.mkdir(parents=True, exist_ok=True)
    pid_file_for("backend").write_text(f"{os.getpid()}\n")

    result = CliRunner().invoke(
        app, ["--home", str(home), "start", "backend"], env=_SESSION
    )

    assert result.exit_code == 0, result.output
    assert "backend already running" in result.output


@_linux_only
def test_the_daemon_reaps_an_exited_child_without_proc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("waypointctl.process._PROC", Path("/nowhere"))
    child = subprocess.Popen(["sh", "-c", "exit 0"], start_new_session=True)
    # Waits for the exit and leaves the child to be reaped.
    os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)

    assert not _is_unreaped_child(child.pid)


@_linux_only
def test_the_daemon_leaves_a_leader_unreaped_while_its_group_runs() -> None:
    leader = subprocess.Popen(["sh", "-c", "sleep 30 & exit 0"], start_new_session=True)
    try:
        assert wait_until(lambda: not is_pid_running(leader.pid), timeout=10)

        assert _is_unreaped_child(leader.pid)
        assert is_service_running(leader.pid)
    finally:
        os.killpg(leader.pid, signal.SIGKILL)
    assert wait_until(lambda: not _is_unreaped_child(leader.pid), timeout=10)


def test_every_plugin_s_shell_variable_is_a_session_variable() -> None:
    backends = Path(__file__).parents[2] / "backend" / "src" / "waypoint" / "backends"
    declared = {
        name
        for plugin in backends.glob("*/plugin.py")
        for name in re.findall(r'shell_session_env_var="(\w+)"', plugin.read_text())
    }

    assert declared and declared <= SESSION_VARIABLES


@pytest.mark.parametrize(
    ("env", "dotenv", "config", "configured"),
    [
        ({"WAYPOINT_PASSWORD": "own"}, "", "", True),
        ({}, "WAYPOINT_PASSWORD=own\n", "", True),
        ({}, "", 'port: 8787\npassword: "own"\n', True),
        ({}, "", "", False),
        ({}, "", "password: change-me\n", False),
        ({}, "", "# password: own\npassword:\n", False),
        ({}, "", "plugin_configs:\n  other:\n    password: nested\n", False),
        ({"WAYPOINT_PASSWORD": "change-me"}, "", "", False),
        ({"WAYPOINT_PASSWORD": "change-me"}, "", 'password: "own"\n', False),
        ({"WAYPOINT_PASSWORD": ""}, "", 'password: "own"\n', False),
        ({}, "", "password: null\n", False),
        ({}, "", "password: ~\n", False),
        ({}, "", "password: >-\n  folded\n", False),
        ({}, "", "password: 'change-me'\n", False),
        ({}, "", 'password: "#own"\n', True),
        ({}, "", "password: own  # mine\n", True),
    ],
)
def test_where_a_password_of_one_s_own_is_found(
    tmp_path: Path,
    env: dict[str, str],
    dotenv: str,
    config: str,
    configured: bool,
) -> None:
    home = make_home(tmp_path)
    (home / ".env").write_text(dotenv)
    (home / "backend" / "waypoint.yaml").write_text(config)

    assert password_configured(home, {**os.environ, **env}) is configured
