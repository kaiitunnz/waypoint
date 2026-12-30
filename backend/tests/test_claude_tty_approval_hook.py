"""The ``PermissionRequest`` hook command, run as Claude runs it."""

import json
import os
import signal
import stat
import subprocess
import time
from pathlib import Path

import pytest

from waypoint.backends.claude_tty.approval_hook import (
    REQUEST_KEEP,
    REQUEST_LIMIT,
    hook_command,
)

PAYLOAD = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}}).encode()


def _run(folder: Path, payload: bytes = PAYLOAD) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["sh", "-c", hook_command(str(folder))],
        input=payload,
        capture_output=True,
        timeout=30,
    )


def _silent_success(done: subprocess.CompletedProcess[bytes]) -> bool:
    return done.returncode == 0 and not done.stdout and not done.stderr


def test_files_the_request_readable_by_the_user_alone(tmp_path: Path) -> None:
    folder = tmp_path / "a folder's requests"
    folder.mkdir()

    assert _silent_success(_run(folder))

    (filed,) = folder.iterdir()
    assert filed.suffix == ".json"
    assert filed.read_bytes() == PAYLOAD
    assert stat.S_IMODE(filed.stat().st_mode) == 0o600


def test_a_folder_that_is_gone_turns_it_off(tmp_path: Path) -> None:
    folder = tmp_path / "gone"

    assert _silent_success(_run(folder, b"x" * (4 * REQUEST_LIMIT)))

    assert not folder.exists()


def test_a_folder_it_cannot_write_to_is_left_alone(tmp_path: Path) -> None:
    folder = tmp_path / "locked"
    folder.mkdir(mode=0o500)
    if _writable(folder / "probe"):
        pytest.skip("the user can write to any folder")

    assert _silent_success(_run(folder))

    assert list(folder.iterdir()) == []


def _writable(path: Path) -> bool:
    try:
        path.touch()
    except OSError:
        return False
    path.unlink()
    return True


def test_keeps_a_long_request_cut_one_byte_past_the_limit(tmp_path: Path) -> None:
    assert _silent_success(_run(tmp_path, b"x" * (REQUEST_LIMIT + 1000)))

    (filed,) = tmp_path.iterdir()
    assert filed.stat().st_size == REQUEST_LIMIT + 1


def test_keeps_only_the_newest_files(tmp_path: Path) -> None:
    for index in range(REQUEST_KEEP + 3):
        assert _silent_success(_run(tmp_path, f'{{"n": {index}}}'.encode()))

    assert len(list(tmp_path.iterdir())) == REQUEST_KEEP


def test_a_hook_killed_while_reading_leaves_no_part_of_the_request(
    tmp_path: Path,
) -> None:
    hook = subprocess.Popen(
        ["sh", "-c", hook_command(str(tmp_path))],
        stdin=subprocess.PIPE,
        start_new_session=True,
    )
    assert hook.stdin is not None
    hook.stdin.write(b'{"tool_name": "Write", "tool_input": {"content": "secret')
    hook.stdin.flush()
    deadline = time.monotonic() + 10
    while not list(tmp_path.iterdir()) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert list(tmp_path.iterdir())

    os.killpg(hook.pid, signal.SIGTERM)
    hook.wait(timeout=10)

    assert list(tmp_path.iterdir()) == []
