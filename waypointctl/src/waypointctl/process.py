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
    try:
        raw = (_PROC / str(pid) / "stat").read_bytes()
    except OSError:
        return None
    # The command name before the last ")" may hold spaces and parentheses.
    fields = raw.rpartition(b")")[2].split()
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
    # False where /proc cannot be read.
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
    # A service's pid file names its group's leader. An exited leader that is not
    # reaped counts while a member of the group runs.
    return is_pid_running(pid) or (_is_zombie(pid) and group_has_running_member(pid))


def read_pid_file(path: Path) -> int | None:
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    if not raw.isdigit():
        return None
    # 0 names no process, and signalling it reaches the caller's own group.
    return int(raw) or None


def write_pid_file(path: Path, pid: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{pid}\n", encoding="utf-8")


def running_pid(path: Path) -> int | None:
    pid = read_pid_file(path)
    if pid is None or is_service_running(pid):
        return pid
    path.unlink(missing_ok=True)
    return None
