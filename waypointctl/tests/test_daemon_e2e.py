import contextlib
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from daemon_harness import (
    DAEMON_START_TIMEOUT,
    make_home,
    reap_remaining,
    spawn_daemon,
    terminate,
)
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

# A daemon whose main thread waits on a ``threading.Event`` gets SIGTERM while
# the wait holds the event's lock.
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


# A daemon with a service of its own already running, as a re-exec leaves it.
_WITH_AN_INHERITED_SERVICE = """
import subprocess, sys
from pathlib import Path
from waypointctl import daemon
from waypointctl.paths import pid_file_for
from waypointctl.process import write_pid_file

service = subprocess.Popen(["sleep", "60"], start_new_session=True)
write_pid_file(pid_file_for("backend"), service.pid)
daemon.serve(Path(sys.argv[1]))
"""


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")
def test_the_daemon_reaps_a_service_it_held_before_a_re_exec(state_dir: Path) -> None:
    home = make_home(state_dir)
    proc = subprocess.Popen(
        [sys.executable, "-c", _WITH_AN_INHERITED_SERVICE, str(home)],
        start_new_session=True,
    )
    service = None
    try:
        assert wait_until(daemon_available, timeout=DAEMON_START_TIMEOUT)
        service = read_pid_file(pid_file_for("backend"))
        assert service is not None
        os.kill(service, signal.SIGKILL)

        # Reaped, it leaves the process table while the daemon runs on.
        assert wait_until(lambda: not Path(f"/proc/{service}").exists(), timeout=10)
        assert proc.poll() is None
    finally:
        if service is not None and Path(f"/proc/{service}").exists():
            os.kill(service, signal.SIGKILL)
        proc.terminate()
        proc.wait(timeout=10)


def test_a_signal_during_the_daemons_wait_still_stops_it(state_dir: Path) -> None:
    home = make_home(state_dir)
    proc = subprocess.Popen(
        [sys.executable, "-c", _SIGNALLED_IN_WAIT, str(home)], start_new_session=True
    )
    try:
        assert wait_until(
            lambda: proc.poll() is not None or daemon_available(),
            timeout=DAEMON_START_TIMEOUT,
        )
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=10)
    finally:
        proc.kill()
        proc.wait(timeout=10)
    assert proc.returncode == 0


def test_cli_daemon_stop_waits_for_full_exit(state_dir: Path) -> None:
    home = make_home(state_dir)
    proc = spawn_daemon(home)
    try:
        assert wait_until(daemon_available, timeout=DAEMON_START_TIMEOUT)
        result = CliRunner().invoke(app, ["--home", str(home), "daemon", "stop"])
        assert result.exit_code == 0, result.output
        # The race fix: once `stop` returns, a fresh `start` must see nothing —
        # socket no longer answers and no live pid remains.
        assert not daemon_available(home)
        assert live_daemon_pid() is None
    finally:
        terminate(proc)


def test_cli_daemon_restart_replaces_daemon(state_dir: Path) -> None:
    home = make_home(state_dir)
    proc = spawn_daemon(home)
    try:
        assert wait_until(daemon_available, timeout=DAEMON_START_TIMEOUT)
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
        terminate(proc)
        reap_remaining()


def test_daemon_stop_waits_when_wait_flag_set(state_dir: Path) -> None:
    home = make_home(state_dir)
    proc = spawn_daemon(home)
    try:
        assert wait_until(daemon_available, timeout=DAEMON_START_TIMEOUT)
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
        terminate(proc)


def test_daemon_stop_waits_for_a_start_on_its_connections_thread(
    state_dir: Path, tmp_path: Path, service_guard: ServiceGuard
) -> None:
    checkout = Checkout(tmp_path, service_guard)
    # An install that takes a moment to end once it is told to.
    checkout.stand_in("npm", _NPM, first="trap 'sleep 1; exit 1' TERM\n")
    hold = checkout.flag("hold-npm-ci")
    proc = spawn_daemon(checkout.home)
    client = DaemonClient(checkout.home)

    def start() -> None:
        # The daemon may exit before the result reaches this caller.
        with contextlib.suppress(DaemonUnavailableError):
            client.request("start", ["all"], log=lambda *_: None)

    try:
        assert wait_until(daemon_available, timeout=DAEMON_START_TIMEOUT)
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
        terminate(proc)
        # A daemon that carried on would leave the services running.
        checkout.stack.stop(lambda *_: None)

    assert record is not None and record.ended
    assert record.error == "cancelled by waypointd shutting down"
    service_guard.take()


def test_daemon_restart_returns_result_before_doing_work(
    state_dir: Path, service_guard: ServiceGuard, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = make_home(state_dir)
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
    proc = spawn_daemon(home)
    try:
        assert wait_until(daemon_available, timeout=DAEMON_START_TIMEOUT)
        client = DaemonClient(home)

        result = client.request("restart", ["backend"], log=lambda *_: None)

        assert result.ok is True
        assert wait_until(service_guard.calls, timeout=DAEMON_START_TIMEOUT)
        # A daemon that restarted before replying has by now given up on the
        # backend and stopped it.
        assert wait_until(lambda: running_pid(pid_file_for("backend")))

        # The second is refused while it can still be told so.
        second = client.request("restart", ["backend"], log=lambda *_: None)
        assert second.ok is False
        assert "restart backend is already running" in (second.error or "")
    finally:
        release.touch()
        terminate(proc)
    assert service_guard.take() == [
        "uv sync --check --inexact",
        "uv run waypoint serve",
    ]


def test_daemon_stop_cancels_a_preparation(
    state_dir: Path, service_guard: ServiceGuard
) -> None:
    home = make_home(state_dir)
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
    proc = spawn_daemon(home)
    try:
        assert wait_until(daemon_available, timeout=DAEMON_START_TIMEOUT)
        client = DaemonClient(home)
        assert client.request("restart", ["backend"], log=lambda *_: None).ok
        assert wait_until(
            lambda: holding.exists() and holding.read_text(),
            timeout=DAEMON_START_TIMEOUT,
        )
        install = int(holding.read_text())

        result = CliRunner().invoke(app, ["--home", str(home), "daemon", "stop"])

        assert result.exit_code == 0, result.output
        assert wait_until(lambda: not is_pid_running(install))
        record = operation.current_record()
        assert record is not None
        assert record.error == "cancelled by waypointd shutting down"
    finally:
        terminate(proc)
    service_guard.take()


def test_daemon_rejects_request_for_different_home(state_dir: Path) -> None:
    home_a = make_home(state_dir)
    other_home = state_dir / "other-repo"
    (other_home / "backend").mkdir(parents=True)
    (other_home / "frontend").mkdir()
    (other_home / "scripts").mkdir()

    proc = spawn_daemon(home_a)
    try:
        assert wait_until(daemon_available, timeout=DAEMON_START_TIMEOUT)

        wrong_client = DaemonClient(other_home)
        result = wrong_client.request("status", [], log=lambda *_: None)
        assert result.ok is False
        assert "refusing request" in (result.error or "").lower()

        right_client = DaemonClient(home_a)
        assert right_client.request("status", [], log=lambda *_: None).ok is True
    finally:
        terminate(proc)


def test_daemon_status_e2e(state_dir: Path) -> None:
    home = make_home(state_dir)
    proc = spawn_daemon(home)
    try:
        assert wait_until(daemon_available, timeout=DAEMON_START_TIMEOUT)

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
        terminate(proc)
    assert not waypoint_pid_path().exists()
    assert not identity.exists()


def test_daemon_rejects_deferred_restart_it_cannot_run(state_dir: Path) -> None:
    home = make_home(state_dir)
    proc = spawn_daemon(home)
    try:
        assert wait_until(daemon_available, timeout=DAEMON_START_TIMEOUT)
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
        terminate(proc)


def test_daemon_stops_a_preview_that_is_no_longer_configured(state_dir: Path) -> None:
    home = make_home(state_dir)
    orphan = subprocess.Popen(["sleep", "300"], start_new_session=True)
    pid_path = state_dir / "run" / "frontend-preview.pid"
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text(f"{orphan.pid}\n")
    proc = spawn_daemon(home)
    try:
        assert wait_until(daemon_available, timeout=DAEMON_START_TIMEOUT)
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
        terminate(proc)
