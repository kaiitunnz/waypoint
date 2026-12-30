"""The ``PermissionRequest`` hook: the command, run as Claude runs it, and how a
launch loads it and a session ends it."""

import asyncio
import json
import os
import shutil
import signal
import stat
import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from waypoint.backends.claude_code import version as version_mod
from waypoint.backends.claude_tty import plugin as plugin_mod
from waypoint.backends.claude_tty.approval_hook import (
    HOOK_STATE_KEY,
    PLUGIN_ARG,
    REQUEST_KEEP,
    REQUEST_LIMIT,
    LocalHookHost,
    hook_command,
)
from waypoint.backends.claude_tty.byte_source import LocalTranscriptByteSource
from waypoint.backends.claude_tty.hook_calls import HookCalls
from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin
from waypoint.schemas import SessionRecord, SessionSource, SessionStatus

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
    start = b'{"tool_name": "Write", "tool_input": {"content": "secret'
    # Enough to be written out, which happens only once the hook can clean up.
    hook.stdin.write(start + b"x" * 65536)
    hook.stdin.flush()
    deadline = time.monotonic() + 10
    while not any(p.stat().st_size for p in tmp_path.iterdir()):
        assert time.monotonic() < deadline
        time.sleep(0.05)

    os.killpg(hook.pid, signal.SIGTERM)
    hook.wait(timeout=10)

    assert list(tmp_path.iterdir()) == []


def _runtime(sessions_dir: Path, launch_target: object = None) -> MagicMock:
    runtime = MagicMock()
    runtime.settings.sessions_dir = sessions_dir
    runtime.settings.plugin_config.return_value = None
    runtime._find_launch_target.return_value = launch_target
    runtime._command_for_backend.side_effect = lambda _, args, *a, **kw: list(args)
    return runtime


async def _command(
    plugin: ClaudeTtyPlugin, runtime: MagicMock, session_id: str = "s1"
) -> tuple[list[str], dict[str, str]]:
    launch = await plugin._pane_command(
        runtime, session_id, ["--session-id", "t"], None, "/tmp", {}
    )
    return launch.command, launch.state()


@pytest.fixture
def cli_version(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, ...] | None]:
    """The version the local ``claude`` reports; set ``[0]`` to change it."""
    reported: list[tuple[int, ...] | None] = [(2, 1, 358)]
    monkeypatch.setattr(plugin_mod, "detect_claude_cli_version", lambda *_: reported[0])
    return reported


def _hook_of(command: list[str]) -> Path:
    assert command.count(PLUGIN_ARG) == 1
    return Path(command[command.index(PLUGIN_ARG) + 1])


@pytest.mark.parametrize("version", [(2, 1, 358), (2, 1, 0), None])
async def test_a_launch_loads_the_hook_as_a_plugin_of_its_own(
    tmp_path: Path,
    cli_version: list[tuple[int, ...] | None],
    version: tuple[int, ...] | None,
) -> None:
    cli_version[0] = version
    plugin = ClaudeTtyPlugin()

    command, state = await _command(plugin, _runtime(tmp_path))

    plugin_dir = _hook_of(command)
    folder = plugin_dir.parent
    assert state == {HOOK_STATE_KEY: str(folder)}
    assert folder.is_relative_to(tmp_path / "s1" / ".waypoint-private")
    assert json.loads((plugin_dir / "hooks" / "hooks.json").read_text())
    assert stat.S_IMODE((plugin_dir / "hooks" / "hooks.json").stat().st_mode) == 0o400
    assert list((folder / "requests").iterdir()) == []


@pytest.mark.parametrize("version", [(2, 0, 99), (1, 9, 0)])
async def test_an_older_claude_is_launched_without_the_hook(
    tmp_path: Path,
    cli_version: list[tuple[int, ...] | None],
    version: tuple[int, ...],
) -> None:
    cli_version[0] = version

    command, state = await _command(ClaudeTtyPlugin(), _runtime(tmp_path))

    assert PLUGIN_ARG not in command
    assert state == {}
    assert not (tmp_path / "s1").exists()


async def test_each_launch_and_each_session_has_a_folder_of_its_own(
    tmp_path: Path, cli_version: list[tuple[int, ...] | None]
) -> None:
    plugin = ClaudeTtyPlugin()
    runtime = _runtime(tmp_path)
    first = _hook_of((await _command(plugin, runtime))[0]).parent
    (first / "requests" / "old.json").write_text("{}")
    other = _hook_of((await _command(plugin, runtime, "s2"))[0]).parent
    (other / "requests" / "kept.json").write_text("{}")

    second = _hook_of((await _command(plugin, runtime))[0]).parent

    assert second != first and not first.exists()
    assert list((second / "requests").iterdir()) == []
    assert [p.name for p in (other / "requests").iterdir()] == ["kept.json"]


async def test_an_ssh_launch_without_a_readable_version_has_no_hook(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(plugin_mod, "probe_remote_claude_cli_version", lambda *_: None)
    target = MagicMock()
    target.default_cwd = "/srv"

    launch = await ClaudeTtyPlugin()._pane_command(
        _runtime(tmp_path, target), "s1", [], target, "", {}
    )

    assert launch.state() == {}
    assert PLUGIN_ARG not in launch.command


async def test_a_hook_that_cannot_be_written_leaves_the_launch_without_it(
    tmp_path: Path, cli_version: list[tuple[int, ...] | None]
) -> None:
    (tmp_path / "s1").write_text("a file where the folder goes")

    command, state = await _command(ClaudeTtyPlugin(), _runtime(tmp_path))

    assert PLUGIN_ARG not in command
    assert state == {}


async def _hooked_session(
    plugin: ClaudeTtyPlugin, runtime: MagicMock
) -> tuple[SessionRecord, Path]:
    command, state = await _command(plugin, runtime)
    now = datetime.now(UTC)
    session = SessionRecord(
        id="s1",
        backend="claude_code",
        source=SessionSource.MANAGED,
        transport="claude_tty",
        title="t",
        cwd="/tmp",
        status=SessionStatus.RUNNING,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/r",
        structured_log_path="/e",
        transport_state=state,
    )
    hooks = _hook_of(command).parent.parent
    assert hooks.exists()
    return session, hooks


async def test_claude_is_given_a_permission_hook_that_files_what_waypoint_reads(
    tmp_path: Path, cli_version: list[tuple[int, ...] | None]
) -> None:
    command, state = await _command(ClaudeTtyPlugin(), _runtime(tmp_path))
    hooks = json.loads((_hook_of(command) / "hooks" / "hooks.json").read_text())

    ((event, (entry,)),) = hooks["hooks"].items()
    (hook,) = entry["hooks"]
    assert (event, entry["matcher"], hook["type"]) == (
        "PermissionRequest",
        "*",
        "command",
    )

    # Run as Claude runs it, and read as the watcher does.
    request = {
        "hook_event_name": "PermissionRequest",
        "tool_name": "Bash",
        "tool_input": {"command": "ls"},
        "cwd": "/tmp",
    }
    done = subprocess.run(
        ["sh", "-c", hook["command"]],
        input=json.dumps(request).encode(),
        capture_output=True,
        timeout=30,
    )
    assert _silent_success(done)
    reader = LocalTranscriptByteSource("/tmp", "thread", str(tmp_path / "config"))
    (call,) = HookCalls(reader, lambda: state[HOOK_STATE_KEY]).pending(None) or []
    assert (call.name, call.input) == ("Bash", {"command": "ls"})


async def test_a_data_folder_holding_a_hook_can_be_removed(
    tmp_path: Path, cli_version: list[tuple[int, ...] | None]
) -> None:
    command, _ = await _command(ClaudeTtyPlugin(), _runtime(tmp_path / "sessions"))
    assert _hook_of(command).exists()

    shutil.rmtree(tmp_path / "sessions")


async def test_a_relaunch_without_the_hook_removes_the_earlier_folder(
    tmp_path: Path, cli_version: list[tuple[int, ...] | None]
) -> None:
    plugin, runtime = ClaudeTtyPlugin(), _runtime(tmp_path)
    folder = _hook_of((await _command(plugin, runtime))[0]).parent
    (folder / "requests" / "a.json").write_text("{}")

    cli_version[0] = (2, 0, 0)
    _, state = await _command(plugin, runtime)

    assert state == {}
    assert not folder.exists()


async def test_terminating_a_session_removes_its_hook_folders(
    tmp_path: Path, cli_version: list[tuple[int, ...] | None]
) -> None:
    plugin = ClaudeTtyPlugin()
    plugin._tmux = MagicMock()
    plugin._tmux.terminate_session = AsyncMock()
    runtime = _runtime(tmp_path)
    session, hooks = await _hooked_session(plugin, runtime)

    # Whatever its latest launch recorded.
    session.transport_state.clear()
    await plugin.terminate_session(runtime, session)

    assert not hooks.exists()


async def test_deleting_a_session_removes_its_hook_folders(
    tmp_path: Path, cli_version: list[tuple[int, ...] | None]
) -> None:
    plugin = ClaudeTtyPlugin()
    runtime = _runtime(tmp_path)
    session, hooks = await _hooked_session(plugin, runtime)

    plugin.on_session_deleted(runtime, session)
    await asyncio.gather(*plugin._removals)

    assert not hooks.exists()


async def test_deleted_sessions_hooks_are_removed_a_few_at_a_time(
    tmp_path: Path,
    cli_version: list[tuple[int, ...] | None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin, runtime = ClaudeTtyPlugin(), _runtime(tmp_path)
    session, _ = await _hooked_session(plugin, runtime)
    release = threading.Event()
    begun: list[str] = []

    def unanswered(host: LocalHookHost, path: str) -> None:
        begun.append(path)
        release.wait(5)

    monkeypatch.setattr(LocalHookHost, "remove_tree", unanswered)
    for _ in range(5):
        plugin.on_session_deleted(runtime, session)
    await asyncio.sleep(0.2)
    running = len(begun)
    release.set()
    await asyncio.gather(*plugin._removals)

    assert (running, len(begun)) == (2, 5)


@pytest.mark.parametrize(
    "stdout, code, version",
    [
        (b"2.1.358 (Claude Code)\n", 0, (2, 1, 358)),
        (b"Welcome to host\n2.0.14 (Claude Code)\n", 0, (2, 0, 14)),
        (b"command not found\n", 127, None),
        (b"2.1.358 (Claude Code)\n", 1, None),
        (b"something 1.2.3\n", 0, None),
    ],
)
def test_reads_the_version_of_the_claude_an_ssh_pane_starts(
    monkeypatch: pytest.MonkeyPatch,
    stdout: bytes,
    code: int,
    version: tuple[int, ...] | None,
) -> None:
    target = MagicMock()
    target.build_remote_exec_args.return_value = ["ssh", "host"]
    monkeypatch.setattr(
        version_mod.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], code, stdout, b""),
    )

    assert (
        version_mod.probe_remote_claude_cli_version(target, "claude", "/srv", {})
        == version
    )


def test_an_ssh_host_too_slow_to_name_its_version_names_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def hang(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("ssh", 1)

    target = MagicMock()
    target.build_remote_exec_args.return_value = ["ssh", "host"]
    monkeypatch.setattr(version_mod.subprocess, "run", hang)

    assert (
        version_mod.probe_remote_claude_cli_version(target, "claude", "/srv", {})
        is None
    )
