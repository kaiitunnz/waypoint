import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

_PROC = Path("/proc")
_BOOT_ID = _PROC / "sys/kernel/random/boot_id"
# Exited, and waiting only to be reaped.
_EXITED_STATES = frozenset({b"Z", b"X"})


class _ProcStat(NamedTuple):
    # The kernel's one-letter process state.
    state: bytes
    # The process group the process belongs to.
    pgrp: int
    # Clock ticks from boot to the start of the process.
    start_ticks: int


def _read_stat(pid: int) -> _ProcStat | None:
    try:
        raw = (_PROC / str(pid) / "stat").read_bytes()
    except OSError:
        return None
    # The command name before the last ")" may hold spaces and parentheses.
    fields = raw.rpartition(b")")[2].split()
    return _ProcStat(state=fields[0], pgrp=int(fields[2]), start_ticks=int(fields[19]))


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


def _ps_start_time(pid: int) -> str | None:
    try:
        result = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            check=False,
            capture_output=True,
            text=True,
            # ps words the time by locale and zone, which a reader may not share.
            env={**os.environ, "LC_ALL": "C", "TZ": "UTC0"},
        )
    except OSError:
        return None
    return result.stdout.strip() or None if result.returncode == 0 else None


def _process_identity(pid: int) -> str | None:
    if not can_read_process_state():
        return _ps_start_time(pid)
    if (stat := _read_stat(pid)) is None:
        return None
    try:
        boot_id = _BOOT_ID.read_text(encoding="utf-8").strip()
    except OSError:
        boot_id = ""
    return f"{boot_id} {stat.start_ticks}".strip()


def _identity_path(path: Path) -> Path:
    # A file of its own: other programs read the pid file as a bare number.
    return path.with_suffix(".identity")


def _identity_allows(path: Path, pid: int) -> bool:
    try:
        record = _identity_path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return True
    recorded_pid, _, recorded = record.partition(" ")
    # No newline is a write cut short.
    if recorded_pid != str(pid) or not recorded.endswith("\n"):
        return True
    live = _process_identity(pid)
    # A differing number of fields is another kind of identity: not comparable.
    if live is None or len(live.split()) != len(recorded.split()):
        return True
    return recorded == f"{live}\n"


def write_pid_file(path: Path, pid: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # The old files go first: the old identity would disown a new process that took
    # the old pid. The pid file goes too, so no reader meets it without its identity.
    remove_pid_file(path)
    path.write_text(f"{pid}\n", encoding="utf-8")
    if identity := _process_identity(pid):
        _identity_path(path).write_text(f"{pid} {identity}\n", encoding="utf-8")


def remove_pid_file(path: Path) -> None:
    # In this order: a reader that misses the identity then sees the pid file gone.
    path.unlink(missing_ok=True)
    _identity_path(path).unlink(missing_ok=True)


def check_pid_file(
    path: Path, is_running: Callable[[int], bool]
) -> tuple[int | None, bool]:
    # The pid in ``path``, and whether the process the file was written for runs.
    while (pid := read_pid_file(path)) is not None:
        live = is_running(pid) and _identity_allows(path, pid)
        # A removal or a new start meanwhile takes the identity from under us.
        if read_pid_file(path) == pid:
            return pid, live
    return None, False


def running_pid(path: Path) -> int | None:
    pid, live = check_pid_file(path, is_service_running)
    if pid is None or live:
        return pid
    remove_pid_file(path)
    return None
