import os
from pathlib import Path
from typing import NamedTuple

_PROC = Path("/proc")
# Exited, and waiting only to be reaped.
_EXITED_STATES = frozenset({b"Z", b"X"})


class _ProcStat(NamedTuple):
    # The kernel's one-letter process state.
    state: bytes
    # The process group the process belongs to.
    pgrp: int


def _read_stat(pid: int) -> _ProcStat | None:
    """``None`` where /proc has nothing to say about ``pid``."""
    try:
        raw = (_PROC / str(pid) / "stat").read_bytes()
    except OSError:
        return None
    # The command name before the last ")" may hold spaces and parentheses.
    fields = raw.rpartition(b")")[2].split()
    if len(fields) < 3:
        return None
    return _ProcStat(state=fields[0], pgrp=int(fields[2]))


def can_read_process_state() -> bool:
    return _read_stat(os.getpid()) is not None


def _is_zombie(pid: int) -> bool:
    stat = _read_stat(pid)
    return stat is not None and stat.state in _EXITED_STATES


def is_pid_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    # A signal also reaches a zombie, which has exited.
    return not _is_zombie(pid)


def group_has_running_member(pgid: int) -> bool:
    """``False`` where /proc cannot be read."""
    try:
        entries = os.listdir(_PROC)
    except OSError:
        return False
    for entry in entries:
        if not entry.isdigit():
            continue
        stat = _read_stat(int(entry))
        if stat and stat.pgrp == pgid and stat.state not in _EXITED_STATES:
            return True
    return False


def is_service_running(pid: int) -> bool:
    """Whether what a pid file names is still running.

    A pid file names the leader of its own process group. A leader that has
    exited but is not reaped counts while a member of that group runs.
    """
    return is_pid_running(pid) or (_is_zombie(pid) and group_has_running_member(pid))


def read_pid_file(path: Path) -> int | None:
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    if not raw.isdigit():
        return None
    return int(raw)


def write_pid_file(path: Path, pid: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{pid}\n", encoding="utf-8")


def remove_if_stale(path: Path) -> None:
    pid = read_pid_file(path)
    if pid is None:
        return
    if not is_service_running(pid):
        path.unlink(missing_ok=True)


def running_pid(path: Path) -> int | None:
    remove_if_stale(path)
    pid = read_pid_file(path)
    if pid is None or not is_service_running(pid):
        return None
    return pid
