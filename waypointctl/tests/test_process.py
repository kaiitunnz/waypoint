import os
import subprocess
from pathlib import Path

import pytest
from process_helpers import (
    exit_without_reaping,
    held_group,
    linux_only,
    state_of,
    wait_until,
)

from waypointctl import process
from waypointctl.procgroup import spawn_detached


def _pid_file(tmp_path: Path, pid: int) -> Path:
    path = tmp_path / "service.pid"
    process.write_pid_file(path, pid)
    return path


def test_a_live_process_is_running() -> None:
    assert process.is_pid_running(os.getpid())


def test_another_users_process_is_running() -> None:
    assert process.is_pid_running(1)


@linux_only
def test_a_zombie_is_not_running() -> None:
    child = subprocess.Popen(["true"])
    try:
        assert wait_until(lambda: state_of(child.pid) == "Z")
        assert not process.is_pid_running(child.pid)
    finally:
        child.wait()


@linux_only
def test_without_proc_a_zombie_reads_as_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    child = subprocess.Popen(["true"])
    try:
        assert wait_until(lambda: state_of(child.pid) == "Z")
        monkeypatch.setattr(process, "_read_stat", lambda _pid: None)
        assert process.is_pid_running(child.pid)
    finally:
        child.wait()


@linux_only
def test_an_exited_leader_is_dropped_from_its_pid_file(tmp_path: Path) -> None:
    with held_group() as (leader,):
        path = _pid_file(tmp_path, leader)
        exit_without_reaping(leader)

        assert process.running_pid(path) is None
        assert not path.exists()


@linux_only
def test_an_exited_leader_stays_while_its_group_runs(tmp_path: Path) -> None:
    with held_group("sleeper") as (leader, _member):
        path = _pid_file(tmp_path, leader)
        exit_without_reaping(leader)

        assert process.running_pid(path) == leader
        assert path.exists()


@linux_only
def test_without_proc_a_later_subprocess_still_reaps_an_exited_service(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(process, "_read_stat", lambda _pid: None)
    pid = spawn_detached(
        ["true"], cwd=tmp_path, env=os.environ.copy(), log_path=tmp_path / "out.log"
    )

    def reaped() -> bool:
        subprocess.run(["true"], check=True)
        return state_of(pid) is None

    assert wait_until(reaped)
