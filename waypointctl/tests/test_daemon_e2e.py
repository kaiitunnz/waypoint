import contextlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from process_helpers import identity_file, wait_until
from service_guard import ServiceGuard
from test_staging import _NPM, Checkout
from typer.testing import CliRunner

from waypointctl import operation
from waypointctl.cli import app
from waypointctl.client import (
    DaemonClient,
    DaemonUnavailableError,
    daemon_available,
    live_daemon_pid,
)
from waypointctl.paths import pid_file_for, waypoint_pid_path, waypoint_socket_path
from waypointctl.process import is_pid_running, read_pid_file, running_pid


@pytest.fixture
def state_dir(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    # AF_UNIX paths are capped at ~104 chars on macOS, so pytest's tmp_path
    # can be too deep. Use a short root.
    path = Path(tempfile.mkdtemp(prefix="wpctl-", dir="/tmp"))
    monkeypatch.setenv("WAYPOINTCTL_STATE_DIR", str(path))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _make_home(root: Path) -> Path:
    home = root / "repo"
    (home / "backend").mkdir(parents=True)
    (home / "frontend").mkdir()
    (home / "scripts").mkdir()
    return home


# Daemon startup (subprocess spawn + import + socket bind) can be slow on a
# loaded CI runner, so allow generous headroom; the wait returns as soon as the
# daemon is up.
_DAEMON_START_TIMEOUT = 20.0


def _spawn_daemon(home: Path) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-m", "waypointctl.daemon", "--home", str(home)],
        start_new_session=True,
    )


def _terminate(proc: subprocess.Popen) -> None:
    try:
        os.kill(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


def _reap_remaining(timeout: float = 10.0) -> None:
    # `daemon restart` spawns its replacement via subprocess in-process, so the
    # test owns that child too. Reap any exited children so they don't linger.
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            reaped, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if reaped == 0:
            time.sleep(0.05)


# Runs the daemon with a SIGTERM arriving while its main thread is inside
# ``Event.wait``, holding the event's lock.
_SIGNALLED_IN_WAIT = """
import signal, sys, threading
from pathlib import Path
from types import SimpleNamespace
from waypointctl import daemon

class SignalledEvent(threading.Event):
    def wait(self, timeout=None):
        original = self._cond.wait

        def signalled(remaining=None):
            self._cond.wait = original
            signal.raise_signal(signal.SIGTERM)
            return original(remaining)

        self._cond.wait = signalled
        return super().wait(timeout)

daemon.threading = SimpleNamespace(
    Event=SignalledEvent, Thread=threading.Thread, Lock=threading.Lock
)
daemon.serve(Path(sys.argv[1]))
"""


def test_a_signal_during_the_daemons_wait_still_stops_it(state_dir: Path) -> None:
    home = _make_home(state_dir)
    proc = subprocess.Popen(
        [sys.executable, "-c", _SIGNALLED_IN_WAIT, str(home)], start_new_session=True
    )
    try:
        assert wait_until(
            lambda: proc.poll() is not None or daemon_available(),
            timeout=_DAEMON_START_TIMEOUT,
        )
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=10)
    finally:
        proc.kill()
        proc.wait(timeout=10)
    assert proc.returncode == 0


def test_cli_daemon_stop_waits_for_full_exit(state_dir: Path) -> None:
    home = _make_home(state_dir)
    proc = _spawn_daemon(home)
    try:
        assert wait_until(daemon_available, timeout=_DAEMON_START_TIMEOUT)
        result = CliRunner().invoke(app, ["--home", str(home), "daemon", "stop"])
        assert result.exit_code == 0, result.output
        # The race fix: once `stop` returns, a fresh `start` must see nothing —
        # socket no longer answers and no live pid remains.
        assert not daemon_available(home)
        assert live_daemon_pid() is None
    finally:
        _terminate(proc)


def test_cli_daemon_restart_replaces_daemon(state_dir: Path) -> None:
    home = _make_home(state_dir)
    proc = _spawn_daemon(home)
    try:
        assert wait_until(daemon_available, timeout=_DAEMON_START_TIMEOUT)
        old_pid = read_pid_file(waypoint_pid_path())

        result = CliRunner().invoke(app, ["--home", str(home), "daemon", "restart"])
        assert result.exit_code == 0, result.output

        # ensure_daemon already waited for readiness, so a fresh daemon is live
        # under a new pid.
        assert daemon_available(home)
        new_pid = read_pid_file(waypoint_pid_path())
        assert new_pid is not None and new_pid != old_pid
    finally:
        CliRunner().invoke(app, ["--home", str(home), "daemon", "stop"])
        _terminate(proc)
        _reap_remaining()


def test_daemon_stop_waits_when_wait_flag_set(state_dir: Path) -> None:
    home = _make_home(state_dir)
    proc = _spawn_daemon(home)
    try:
        assert wait_until(daemon_available, timeout=_DAEMON_START_TIMEOUT)
        client = DaemonClient(home)

        logs: list[tuple[str, str]] = []

        def collect(stream: str, line: str) -> None:
            logs.append((stream, line))

        # With wait=True, deferred commands stream progress and the result
        # comes back only after the work is done. No services are running,
        # so stop is fast and we should see the "already stopped" log.
        result = client.request("stop", ["all"], log=collect, wait=True)
        assert result.ok is True
        text = "\n".join(line for _, line in logs)
        assert "stopped" in text or "stopping" in text.lower() or logs
    finally:
        _terminate(proc)


def test_daemon_stop_waits_for_a_start_on_its_connections_thread(
    state_dir: Path, tmp_path: Path, service_guard: ServiceGuard
) -> None:
    checkout = Checkout(tmp_path, service_guard)
    # An install that takes a moment to end once it is told to.
    checkout.stand_in("npm", _NPM, first="trap 'sleep 1; exit 1' TERM\n")
    hold = checkout.flag("hold-npm-ci")
    proc = _spawn_daemon(checkout.home)
    client = DaemonClient(checkout.home)

    def start() -> None:
        # The daemon may exit before the result reaches this caller.
        with contextlib.suppress(DaemonUnavailableError):
            client.request("start", ["all"], log=lambda *_: None)

    try:
        assert wait_until(daemon_available, timeout=_DAEMON_START_TIMEOUT)
        threading.Thread(target=start, daemon=True).start()
        assert wait_until(
            lambda: any(c.startswith("npm ci") for c in service_guard.calls()),
            timeout=30,
        ), service_guard.calls()

        os.kill(proc.pid, signal.SIGTERM)
        proc.wait(timeout=30)
        record = operation.current_record()
    finally:
        hold.unlink(missing_ok=True)
        _terminate(proc)
        # A daemon that carried on would leave the services running.
        checkout.stack.stop(lambda *_: None)

    assert record is not None and record.ended
    assert record.error == "cancelled by waypointd shutting down"
    service_guard.take()


def test_daemon_restart_returns_result_before_doing_work(
    state_dir: Path, service_guard: ServiceGuard, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _make_home(state_dir)
    (home / "backend" / ".venv").mkdir()
    (home / "backend" / ".venv" / "pyvenv.cfg").write_text("")
    # The backend's `uv run` is held until released, so its start cannot end before
    # the checks below short of timing out. It also ends with the state folder, so a
    # failed test leaves nothing behind.
    release = state_dir / "release"
    service_guard.stand_in(
        "uv",
        '[ "$1" = run ] || exit 0\n'
        f'while [ -d "{state_dir}" ] && [ ! -e "{release}" ]; do sleep 0.05; done',
    )
    # Longer than a loaded runner takes to get through the checks below.
    monkeypatch.setenv("WAYPOINT_STACK_START_TIMEOUT", "30")
    proc = _spawn_daemon(home)
    try:
        assert wait_until(daemon_available, timeout=_DAEMON_START_TIMEOUT)
        client = DaemonClient(home)

        result = client.request("restart", ["backend"], log=lambda *_: None)

        assert result.ok is True
        assert wait_until(service_guard.calls, timeout=_DAEMON_START_TIMEOUT)
        # A daemon that restarted before replying has by now given up on the
        # backend and stopped it.
        assert wait_until(lambda: running_pid(pid_file_for("backend")))

        # The second is refused while it can still be told so.
        second = client.request("restart", ["backend"], log=lambda *_: None)
        assert second.ok is False
        assert "restart backend is already running" in (second.error or "")
    finally:
        release.touch()
        _terminate(proc)
    assert service_guard.take() == [
        "uv sync --check --inexact",
        "uv run waypoint serve",
    ]


def test_daemon_stop_cancels_a_preparation(
    state_dir: Path, service_guard: ServiceGuard
) -> None:
    home = _make_home(state_dir)
    (home / "backend" / ".venv").mkdir()
    (home / "backend" / ".venv" / "pyvenv.cfg").write_text("")
    holding = state_dir / "holding"
    # The install is held until something ends it, or the state folder goes.
    service_guard.stand_in(
        "uv",
        'case "$1 $2" in\n'
        '"sync --check") exit 1 ;;\n'
        '"venv --relocatable") mkdir -p "$3" && : > "$3/pyvenv.cfg" ;;\n'
        f'"sync --compile-bytecode") echo $$ > "{holding}"\n'
        f'  while [ -d "{state_dir}" ]; do sleep 0.05; done ;;\n'
        "esac",
    )
    proc = _spawn_daemon(home)
    try:
        assert wait_until(daemon_available, timeout=_DAEMON_START_TIMEOUT)
        client = DaemonClient(home)
        assert client.request("restart", ["backend"], log=lambda *_: None).ok
        assert wait_until(
            lambda: holding.exists() and holding.read_text(),
            timeout=_DAEMON_START_TIMEOUT,
        )
        install = int(holding.read_text())

        result = CliRunner().invoke(app, ["--home", str(home), "daemon", "stop"])

        assert result.exit_code == 0, result.output
        assert wait_until(lambda: not is_pid_running(install))
        record = operation.current_record()
        assert record is not None
        assert record.error == "cancelled by waypointd shutting down"
    finally:
        _terminate(proc)
    service_guard.take()


def test_daemon_rejects_request_for_different_home(state_dir: Path) -> None:
    home_a = _make_home(state_dir)
    other_home = state_dir / "other-repo"
    (other_home / "backend").mkdir(parents=True)
    (other_home / "frontend").mkdir()
    (other_home / "scripts").mkdir()

    proc = _spawn_daemon(home_a)
    try:
        assert wait_until(daemon_available, timeout=_DAEMON_START_TIMEOUT)

        wrong_client = DaemonClient(other_home)
        result = wrong_client.request("status", [], log=lambda *_: None)
        assert result.ok is False
        assert "refusing request" in (result.error or "").lower()

        right_client = DaemonClient(home_a)
        assert right_client.request("status", [], log=lambda *_: None).ok is True
    finally:
        _terminate(proc)


def test_daemon_status_e2e(state_dir: Path) -> None:
    home = _make_home(state_dir)
    proc = _spawn_daemon(home)
    try:
        assert wait_until(daemon_available, timeout=_DAEMON_START_TIMEOUT)

        pid = read_pid_file(waypoint_pid_path())
        assert pid == proc.pid
        assert waypoint_socket_path().exists()
        identity = identity_file(waypoint_pid_path())
        assert identity.read_text().startswith(f"{pid} ")
        assert live_daemon_pid() == pid

        client = DaemonClient(home)
        logs: list[tuple[str, str]] = []
        result = client.request(
            "status", [], log=lambda s, line: logs.append((s, line))
        )

        assert result.ok is True
        # Status should produce log lines for both services.
        text = "\n".join(line for _, line in logs)
        assert "backend:" in text
        assert "frontend:" in text
    finally:
        _terminate(proc)
    assert not waypoint_pid_path().exists()
    assert not identity.exists()


def test_daemon_rejects_deferred_restart_it_cannot_run(state_dir: Path) -> None:
    home = _make_home(state_dir)
    proc = _spawn_daemon(home)
    try:
        assert wait_until(daemon_available, timeout=_DAEMON_START_TIMEOUT)
        client = DaemonClient(home)

        # Deferred commands ack before running, so a bad target has to be
        # refused up front or the caller would see success.
        preview = client.request("restart", ["frontend-preview"], log=lambda *_: None)
        unknown = client.request("restart", ["teleporter"], log=lambda *_: None)

        assert preview.ok is False
        assert "WAYPOINT_STACK_FRONTEND_PREVIEW_PORT" in (preview.error or "")
        assert unknown.ok is False
        assert "unknown service" in (unknown.error or "")
    finally:
        _terminate(proc)


def test_daemon_stops_a_preview_that_is_no_longer_configured(state_dir: Path) -> None:
    home = _make_home(state_dir)
    orphan = subprocess.Popen(["sleep", "300"], start_new_session=True)
    pid_path = state_dir / "run" / "frontend-preview.pid"
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text(f"{orphan.pid}\n")
    proc = _spawn_daemon(home)
    try:
        assert wait_until(daemon_available, timeout=_DAEMON_START_TIMEOUT)
        client = DaemonClient(home)

        refused = client.request("restart", ["frontend-preview"], log=lambda *_: None)
        stopped = client.request("stop", ["frontend-preview"], log=lambda *_: None)

        assert refused.ok is False
        assert stopped.ok is True
        assert wait_until(lambda: orphan.poll() is not None, timeout=15.0)
        assert wait_until(lambda: not pid_path.exists(), timeout=15.0)
    finally:
        if orphan.poll() is None:
            orphan.kill()
        orphan.wait(timeout=10)
        _terminate(proc)
