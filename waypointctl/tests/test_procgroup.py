import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from process_helpers import (
    exit_without_reaping,
    has_exited,
    held_group,
    linux_only,
    state_of,
    wait_until,
)

from waypointctl import procgroup
from waypointctl.process import is_pid_running, running_pid, write_pid_file
from waypointctl.procgroup import spawn_detached, terminate_group


def test_spawn_detached_writes_log_and_uses_new_session(tmp_path: Path) -> None:
    log_path = tmp_path / "out.log"
    argv = [
        sys.executable,
        "-c",
        "import os, sys, time; print(os.getpgrp(), flush=True); time.sleep(30)",
    ]

    pid = spawn_detached(argv, cwd=tmp_path, env=os.environ.copy(), log_path=log_path)
    try:
        assert wait_until(lambda: log_path.exists() and log_path.read_text().strip())
        printed_pgid = int(log_path.read_text().strip().splitlines()[0])
        assert printed_pgid == pid
        assert os.getpgid(pid) == pid
    finally:
        terminate_group(pid, timeout_seconds=2.0)


def test_terminate_group_kills_descendants(tmp_path: Path) -> None:
    log_path = tmp_path / "out.log"
    # Parent that spawns a child within the same process group.
    script = (
        "import os, subprocess, sys, time;"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']);"
        "print(child.pid, flush=True);"
        "time.sleep(60)"
    )

    pid = spawn_detached(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=os.environ.copy(),
        log_path=log_path,
    )
    try:
        assert wait_until(lambda: log_path.exists() and log_path.read_text().strip())
        child_pid = int(log_path.read_text().strip().splitlines()[0])
        assert is_pid_running(child_pid)

        assert terminate_group(pid, timeout_seconds=2.0) is True
        assert wait_until(lambda: not is_pid_running(pid))
        assert wait_until(lambda: not is_pid_running(child_pid))
    finally:
        if is_pid_running(pid):
            terminate_group(pid, timeout_seconds=2.0)


def test_terminate_group_returns_true_when_pid_already_dead() -> None:
    assert terminate_group(999_999, timeout_seconds=0.5) is True


@pytest.mark.parametrize("sleep_seconds", [30])
def test_terminate_group_sigkill_on_stubborn_child(
    tmp_path: Path, sleep_seconds: int
) -> None:
    log_path = tmp_path / "out.log"
    # Ignore SIGTERM so terminate_group has to escalate to SIGKILL.
    script = (
        "import signal, time;"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
        f"time.sleep({sleep_seconds})"
    )

    pid = spawn_detached(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=os.environ.copy(),
        log_path=log_path,
    )
    try:
        assert wait_until(lambda: is_pid_running(pid))
        assert terminate_group(pid, timeout_seconds=0.5) is True
        assert wait_until(lambda: not is_pid_running(pid), timeout=3.0)
    finally:
        if is_pid_running(pid):
            try:
                os.killpg(os.getpgid(pid), 9)
            except (ProcessLookupError, PermissionError):
                pass


@linux_only
def test_terminate_group_returns_promptly_for_an_exited_leader() -> None:
    with held_group() as (leader,):
        exit_without_reaping(leader)

        started = time.monotonic()
        assert terminate_group(leader, timeout_seconds=5.0) is True
        assert time.monotonic() - started < 2.0


@linux_only
def test_terminate_group_does_not_wait_for_zombie_members() -> None:
    with held_group("exited") as (leader, _member):
        started = time.monotonic()
        assert terminate_group(leader, timeout_seconds=5.0) is True
        assert time.monotonic() - started < 2.0


@linux_only
def test_terminate_group_kills_what_an_exited_leader_left_running() -> None:
    with held_group("stubborn") as (leader, member):
        exit_without_reaping(leader)

        assert terminate_group(leader, timeout_seconds=0.5) is True
        assert has_exited(member)


# The shell reports its member once SIGTERM is back to its default.
_LEADER = "trap '' TERM; sleep 60 & member=$!; trap - TERM; echo $member; {then}"


@linux_only
@pytest.mark.parametrize("then", ["exec sleep 60", "exit 0"])
def test_terminate_group_kills_a_stubborn_member_of_its_own_child(
    tmp_path: Path, then: str
) -> None:
    log_path = tmp_path / "out.log"
    leader = spawn_detached(
        ["sh", "-c", _LEADER.format(then=then)],
        cwd=tmp_path,
        env=os.environ.copy(),
        log_path=log_path,
    )
    member = 0
    try:
        assert wait_until(lambda: log_path.exists() and log_path.read_text().strip())
        member = int(log_path.read_text())
        if then == "exit 0":
            assert wait_until(lambda: state_of(leader) == "Z")

        assert terminate_group(leader, timeout_seconds=0.5) is True
        assert has_exited(member)
    finally:
        if member and not has_exited(member):
            os.kill(member, signal.SIGKILL)


@linux_only
def test_terminate_group_kills_only_a_non_leader_itself() -> None:
    with held_group("stubborn", "stubborn") as (_leader, target, mate):
        assert terminate_group(target, timeout_seconds=0.5) is True
        assert has_exited(target)
        assert not has_exited(mate)


@linux_only
def test_terminate_group_sends_sigterm_to_the_group_of_a_non_leader() -> None:
    with held_group("sleeper", "sleeper") as (_leader, target, mate):
        assert terminate_group(target, timeout_seconds=5.0) is True
        assert wait_until(lambda: has_exited(mate))


# Run in its own session: signalling the group here would take the caller down,
# and must not be able to take pytest with it.
_CALLER = """
import subprocess
from waypointctl.procgroup import terminate_group

target = subprocess.Popen(["sleep", "60"])
print(terminate_group(target.pid, timeout_seconds=2.0), flush=True)
"""


def test_terminate_group_never_signals_its_callers_group() -> None:
    source = str(Path(procgroup.__file__).resolve().parents[1])
    caller = subprocess.run(
        [sys.executable, "-c", _CALLER],
        env={**os.environ, "PYTHONPATH": source},
        start_new_session=True,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert caller.stdout == "True\n", caller.stderr


@linux_only
def test_a_service_keeps_its_pid_file_until_its_group_has_exited(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_path = tmp_path / "out.log"
    pid_path = tmp_path / "service.pid"
    leader = spawn_detached(
        ["sh", "-c", _LEADER.format(then="exit 0")],
        cwd=tmp_path,
        env=os.environ.copy(),
        log_path=log_path,
    )
    write_pid_file(pid_path, leader)
    assert wait_until(lambda: state_of(leader) == "Z")
    # Any later subprocess reaps the dropped children that have exited.
    subprocess.run(["true"], check=True)
    assert running_pid(pid_path) == leader

    seen: list[int | None] = []
    sleep = time.sleep

    def observing_sleep(seconds: float) -> None:
        seen.append(running_pid(pid_path))
        sleep(seconds)

    monkeypatch.setattr(time, "sleep", observing_sleep)

    assert terminate_group(leader, timeout_seconds=0.5) is True
    assert seen[0] == leader
    assert has_exited(int(log_path.read_text()))


@pytest.mark.parametrize("group", [0, 1])
def test_terminate_group_signals_the_pid_alone_for_groups_0_and_1(
    monkeypatch: pytest.MonkeyPatch, group: int
) -> None:
    # Faked so that nothing here can signal a real group.
    group_signals: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "killpg", lambda *call: group_signals.append(call))
    target = subprocess.Popen(["sleep", "60"])
    monkeypatch.setattr(os, "getpgid", lambda _pid: group)
    try:
        assert terminate_group(target.pid, timeout_seconds=2.0) is True
        assert group_signals == []
    finally:
        target.kill()
        target.wait()


@linux_only
def test_a_later_spawn_keeps_an_exited_leader_whose_group_runs(tmp_path: Path) -> None:
    pid_path = tmp_path / "service.pid"
    leader = spawn_detached(
        ["sh", "-c", _LEADER.format(then="exit 0")],
        cwd=tmp_path,
        env=os.environ.copy(),
        log_path=tmp_path / "out.log",
    )
    write_pid_file(pid_path, leader)
    assert wait_until(lambda: state_of(leader) == "Z")
    try:
        spawn_detached(
            ["true"],
            cwd=tmp_path,
            env=os.environ.copy(),
            log_path=tmp_path / "next.log",
        )

        assert running_pid(pid_path) == leader
    finally:
        terminate_group(leader, timeout_seconds=0.5)


@linux_only
def test_a_later_spawn_reaps_an_exited_service(tmp_path: Path) -> None:
    env = os.environ.copy()
    exited = spawn_detached(
        ["true"], cwd=tmp_path, env=env, log_path=tmp_path / "out.log"
    )
    assert wait_until(lambda: state_of(exited) == "Z")

    spawn_detached(["true"], cwd=tmp_path, env=env, log_path=tmp_path / "next.log")

    assert state_of(exited) is None
