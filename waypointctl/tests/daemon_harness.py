"""A real waypointd over a made-up checkout, for the daemon tests."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path


def make_home(root: Path) -> Path:
    home = root / "repo"
    (home / "backend").mkdir(parents=True)
    (home / "frontend").mkdir()
    (home / "scripts").mkdir()
    return home


# Daemon startup (subprocess spawn + import + socket bind) can be slow on a
# loaded CI runner, so allow generous headroom; the wait returns as soon as the
# daemon is up.
DAEMON_START_TIMEOUT = 20.0


def spawn_daemon(home: Path) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-m", "waypointctl.daemon", "--home", str(home)],
        start_new_session=True,
    )


def terminate(proc: subprocess.Popen) -> None:
    try:
        os.kill(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


def reap_remaining(timeout: float = 10.0) -> None:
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
