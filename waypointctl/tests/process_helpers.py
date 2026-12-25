"""Real processes in known states, for the liveness and process-group tests."""

import contextlib
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

linux_only = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="reads process state from /proc"
)

# Never reaps until released, so its zombies stay whatever the host's PID 1 does.
_HOLDER = """
import signal, subprocess, sys

def ignore_sigterm():
    signal.signal(signal.SIGTERM, signal.SIG_IGN)

leader = subprocess.Popen(["sleep", "60"], process_group=0)
children = [leader]
for kind in sys.argv[1:]:
    children.append(subprocess.Popen(
        ["true"] if kind == "exited" else ["sleep", "60"],
        process_group=leader.pid,
        preexec_fn=ignore_sigterm if kind == "stubborn" else None,
    ))
print(*[child.pid for child in children], flush=True)
sys.stdin.read()
for child in children:
    child.kill()
    child.wait()
"""


def stat_fields(pid: int) -> list[str]:
    # The fields after the command name, read independently of the code under test.
    return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()


def state_of(pid: int) -> str | None:
    try:
        return stat_fields(pid)[0]
    except OSError:
        return None


def has_exited(pid: int) -> bool:
    return state_of(pid) in (None, "Z")


def wait_until(predicate: Callable[[], object], timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return bool(predicate())


def identity_file(pid_file: Path) -> Path:
    return pid_file.with_suffix(".identity")


# Writes the files of a service whose pid ``pid`` another process has taken.
def record_reused_pid(pid_file: Path, pid: int) -> None:
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    pid_file.write_text(f"{pid}\n")
    identity_file(pid_file).write_text(
        f"{pid} 00000000-0000-0000-0000-000000000000 1\n"
    )


# Yields a process group as [leader, *members], under a parent that never reaps.
# A member is "sleeper", "stubborn" (ignores SIGTERM) or "exited" (a zombie).
@contextlib.contextmanager
def held_group(*members: str) -> Iterator[list[int]]:
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLDER, *members],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert holder.stdin is not None and holder.stdout is not None
    try:
        pids = [int(pid) for pid in holder.stdout.readline().split()]
        zombies = [
            pid for kind, pid in zip(members, pids[1:], strict=True) if kind == "exited"
        ]
        assert wait_until(lambda: all(state_of(pid) == "Z" for pid in zombies))
        yield pids
    finally:
        holder.stdin.close()
        holder.wait(timeout=10)


def exit_without_reaping(pid: int) -> None:
    os.kill(pid, signal.SIGKILL)
    assert wait_until(lambda: state_of(pid) == "Z")
