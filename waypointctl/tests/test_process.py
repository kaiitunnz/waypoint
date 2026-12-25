import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from process_helpers import (
    exit_without_reaping,
    has_exited,
    held_group,
    linux_only,
    record_another_process,
    state_of,
    wait_until,
)

from waypointctl import process


def _pid_file(tmp_path: Path, pid: int) -> Path:
    path = tmp_path / "service.pid"
    process.write_pid_file(path, pid)
    return path


def _identity_file(pid_file: Path) -> Path:
    return pid_file.with_suffix(".identity")


def _start_ticks(pid: int) -> str:
    return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]


# A host with no ``/proc``, whose ``ps`` prints the returned file and fails without it.
@pytest.fixture
def ps_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(process, "_PROC", tmp_path / "no-proc")
    bin_dir = tmp_path / "ps-bin"
    bin_dir.mkdir()
    answer = tmp_path / "ps-answer"
    script = bin_dir / "ps"
    script.write_text(
        f'#!/bin/sh\necho "$LC_ALL $TZ $*" >> "{tmp_path}/ps-calls"\ncat "{answer}"\n'
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir), prepend=os.pathsep)
    return answer


def test_a_live_process_is_running_whoever_owns_it() -> None:
    assert process.is_pid_running(os.getpid())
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
        assert _identity_file(path).read_text().startswith(f"{leader} ")


def test_a_pid_file_holding_0_names_no_process(tmp_path: Path) -> None:
    path = _pid_file(tmp_path, 0)

    assert process.read_pid_file(path) is None
    assert process.running_pid(path) is None


@linux_only
def test_a_pid_file_stays_a_number_beside_what_identifies_its_process(
    tmp_path: Path,
) -> None:
    boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    with held_group() as (leader,):
        path = _pid_file(tmp_path, leader)

        assert path.read_text() == f"{leader}\n"
        identity = f"{leader} {boot_id} {_start_ticks(leader)}\n"
        assert _identity_file(path).read_text() == identity
        assert process.running_pid(path) == leader


@linux_only
def test_a_pid_another_process_holds_reads_as_stopped(tmp_path: Path) -> None:
    path = tmp_path / "service.pid"
    with held_group("sleeper") as group:
        record_another_process(path, group[0])

        assert process.running_pid(path) is None
        assert not path.exists()
        assert not _identity_file(path).exists()
        assert not any(has_exited(pid) for pid in group)


@pytest.mark.parametrize(
    "identity",
    [
        None,  # written by an older waypointctl or by waypoint.sh
        "1 00000000-0000-0000-0000-000000000000 1\n",  # left by another pid
        "{pid} 00000000-0000-0000-0000-000000000000 1",  # cut short
        "{pid} 1\n",  # another kind
    ],
)
def test_a_pid_no_identity_speaks_for_is_believed(
    tmp_path: Path, identity: str | None
) -> None:
    path = tmp_path / "service.pid"
    path.write_text(f"{os.getpid()}\n")
    if identity is not None:
        _identity_file(path).write_text(identity.format(pid=os.getpid()))

    assert process.running_pid(path) == os.getpid()


@linux_only
def test_without_a_boot_id_the_start_time_identifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(process, "_BOOT_ID", tmp_path / "no-boot-id")
    path = _pid_file(tmp_path, os.getpid())
    start = _start_ticks(os.getpid())

    assert _identity_file(path).read_text() == f"{os.getpid()} {start}\n"
    assert process.running_pid(path) == os.getpid()

    _identity_file(path).write_text(f"{os.getpid()} {int(start) + 1}\n")
    assert process.running_pid(path) is None


def test_without_proc_ps_identifies_the_process(
    tmp_path: Path, ps_answer: Path
) -> None:
    ps_answer.write_text("Thu Dec  5 12:34:56 2026    \n")
    path = _pid_file(tmp_path, os.getpid())

    identity = f"{os.getpid()} Thu Dec  5 12:34:56 2026\n"
    assert _identity_file(path).read_text() == identity
    assert process.running_pid(path) == os.getpid()
    calls = (tmp_path / "ps-calls").read_text().splitlines()
    assert set(calls) == {f"C UTC0 -o lstart= -p {os.getpid()}"}

    ps_answer.write_text("Fri Dec  6 08:00:00 2026\n")
    assert process.running_pid(path) is None
    assert not path.exists()


def test_a_pid_is_believed_when_ps_fails(tmp_path: Path, ps_answer: Path) -> None:
    ps_answer.write_text("Thu Dec  5 12:34:56 2026\n")
    path = _pid_file(tmp_path, os.getpid())
    ps_answer.unlink()

    assert process.running_pid(path) == os.getpid()


def test_a_pid_is_believed_where_nothing_can_identify_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(process, "_PROC", tmp_path / "no-proc")
    monkeypatch.setenv("PATH", str(tmp_path / "no-ps"))
    path = tmp_path / "service.pid"
    record_another_process(path, os.getpid())

    assert process.running_pid(path) == os.getpid()

    process.write_pid_file(path, os.getpid())
    assert not _identity_file(path).exists()


def test_a_removal_during_the_check_does_not_pass_a_stale_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "service.pid"
    record_another_process(path, os.getpid())

    # Between the read of the pid file and the read of the identity.
    def removed_meanwhile(_pid: int) -> bool:
        path.unlink(missing_ok=True)
        _identity_file(path).unlink(missing_ok=True)
        return True

    monkeypatch.setattr(process, "is_service_running", removed_meanwhile)

    assert process.running_pid(path) is None


def test_a_new_start_during_the_check_keeps_its_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "service.pid"
    path.write_text(f"{os.getppid()}\n")

    def restarted_meanwhile(pid: int) -> bool:
        if pid != os.getppid():
            return True
        process.write_pid_file(path, os.getpid())
        return False

    monkeypatch.setattr(process, "is_service_running", restarted_meanwhile)

    assert process.running_pid(path) == os.getpid()
    assert path.exists() and _identity_file(path).exists()


def test_a_reader_is_not_misled_between_the_steps_of_a_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The new process has taken the pid that the stale files name.
    path = tmp_path / "service.pid"
    record_another_process(path, os.getpid())
    seen: list[bool] = []

    def then_read(operation: Callable[..., Any]) -> Callable[..., None]:
        def step(target: Path, *args: Any, **kwargs: Any) -> None:
            operation(target, *args, **kwargs)
            seen.append(process.check_pid_file(path, lambda _pid: True)[1])

        return step

    # Undone before the fixtures' teardown, which unlinks too.
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", then_read(Path.unlink))
        patch.setattr(Path, "write_text", then_read(Path.write_text))
        process.write_pid_file(path, os.getpid())

    # Not running while the old files go, running once the new pid is written.
    assert seen == [False, False, True, True]
