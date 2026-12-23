import contextlib
import os
import signal
import subprocess
import time
from pathlib import Path

from waypointctl.process import (
    can_read_process_state,
    group_has_running_member,
    is_pid_running,
    is_service_running,
)

# Held so that ``subprocess`` does not reap a service behind our back: it reaps a
# dropped child at its next spawn, after which an exited leader no longer stands
# for the group it led.
_spawned: dict[int, subprocess.Popen[bytes]] = {}


def spawn_detached(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    log_path: Path,
) -> int:
    _reap_stopped()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as log_file:
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    # Without /proc an exited child reads as running, so nothing would reap it.
    if can_read_process_state():
        _spawned[proc.pid] = proc
    return proc.pid


def _reap_stopped() -> None:
    for pid, proc in list(_spawned.items()):
        if not is_service_running(pid):
            proc.poll()
            _spawned.pop(pid, None)


def terminate_group(
    pid: int,
    *,
    timeout_seconds: float = 10.0,
    poll_interval_seconds: float = 0.1,
) -> bool:
    """Stop ``pid`` and, where it leads its own group, every member of it."""
    # Asked before anything reaps the pid, which then no longer names a group.
    try:
        pgid = os.getpgid(pid)
    except ProcessLookupError:
        with contextlib.suppress(ChildProcessError):
            os.waitpid(pid, os.WNOHANG)
        return True

    # killpg would reach our own group (0, or ours) or every process of the user (1).
    pid_only = pgid <= 1 or pgid == os.getpgrp()
    # Only a group that ``pid`` leads, as ``spawn_detached`` makes it, is waited
    # for and killed whole.
    group = pgid if pgid == pid and not pid_only else None
    if _is_dead(pid, group):
        return True

    _signal(pid, None if pid_only else pgid, signal.SIGTERM)
    if _wait_dead(pid, group, timeout_seconds, poll_interval_seconds):
        return True

    _signal(pid, group, signal.SIGKILL)
    return _wait_dead(pid, group, 2.0, poll_interval_seconds)


def _wait_dead(pid: int, group: int | None, timeout: float, poll: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _is_dead(pid, group):
            return True
        time.sleep(poll)
    return _is_dead(pid, group)


def _is_dead(pid: int, group: int | None) -> bool:
    # The group first: reaping the leader while a member runs would make the
    # service read as stopped while it may still hold its port.
    if group is not None and group_has_running_member(group):
        return False
    try:
        reaped, _ = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        return not is_pid_running(pid)
    return reaped == pid


def _signal(pid: int, group: int | None, sig: int) -> None:
    """Signal ``group``, or ``pid`` alone where there is none."""
    with contextlib.suppress(ProcessLookupError):
        if group is None:
            os.kill(pid, sig)
        else:
            os.killpg(group, sig)
