"""A linked server's message is typed into a terminal only where the agent is there
to take it: behind an agent that ended, a pane may hold a shell, which would run the
message as commands."""

import asyncio
import logging
import shutil
import tempfile
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from waypoint.backends.tmux.adapter import TmuxTarget
from waypoint.backends.tmux.transport import TmuxTransport
from waypoint.links.records import Incoming, Link
from waypoint.runtime import SessionRuntime
from waypoint.schemas import (
    HeldMessageOrigin,
    HeldReason,
    PeerInputRequest,
    PeerSender,
    SessionRecord,
    SessionSource,
    SessionStatus,
)
from waypoint.settings import Settings
from waypoint.storage import Storage

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None, reason="needs tmux")

PEER = "b" * 32
# What Codex's input box shows, which a shell prompt can show too.
MARK = "›"


async def tmux(*args: str) -> str:
    process = await asyncio.create_subprocess_exec(
        "tmux", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    output, _ = await process.communicate()
    return output.decode()


async def until(condition) -> None:
    async with asyncio.timeout(10):
        while not await condition():
            await asyncio.sleep(0.05)


@pytest.fixture
async def tmux_server(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Path]:
    # A short folder, as socket paths are limited, for a tmux server apart from
    # the developer's.
    with tempfile.TemporaryDirectory(prefix="wp-", dir="/tmp") as folder:
        monkeypatch.setenv("TMUX_TMPDIR", folder)
        monkeypatch.delenv("TMUX", raising=False)
        monkeypatch.setenv("SHELL", "/bin/sh")
        await tmux("-f", "/dev/null", "new-session", "-d", "-s", "keep", "sleep 300")
        try:
            yield Path(folder)
        finally:
            await tmux("kill-server")


@pytest.fixture
async def runtime(tmp_path: Path) -> AsyncIterator[SessionRuntime]:
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    runtime = SessionRuntime(settings, Storage(settings.database_path))
    now = datetime.now(UTC)
    runtime.storage.links.save(
        Link(
            server_id=PEER,
            name="build-box",
            incoming=Incoming(key_hash="hash", read=True, since=now),
        )
    )
    try:
        yield runtime
    finally:
        await runtime.held.stop()


async def terminal_session(
    runtime: SessionRuntime, folder: Path, command: str
) -> SessionRecord:
    """A session Waypoint launched in a terminal, running ``command``."""
    target = await runtime.tmux.start_managed_session(
        "s1", str(folder), ["sh", "-c", command]
    )
    now = datetime.now(UTC)
    return runtime.storage.create_session(
        SessionRecord(
            id="s1",
            backend="codex",
            source=SessionSource.MANAGED,
            transport="tmux",
            transport_state={"tmux_session": "s1", "tmux_pane": target.pane},
            title="Terminal",
            cwd=str(folder),
            status=SessionStatus.IDLE,
            created_at=now,
            updated_at=now,
            last_event_at=now,
            raw_log_path=str(folder / "raw.log"),
            structured_log_path=str(folder / "events.jsonl"),
        )
    )


def message(text: str) -> PeerInputRequest:
    return PeerInputRequest(
        text=text, peer_sender=PeerSender(server_id=PEER, server_name="build-box")
    )


async def test_a_shell_left_behind_takes_no_message(
    runtime: SessionRuntime, tmux_server: Path
) -> None:
    ran = tmux_server / "ran"
    await terminal_session(runtime, tmux_server, f"echo '{MARK} '; exec sh")
    await until(lambda: _shows(MARK))

    held = await runtime.held.deliver(
        "s1", message(f"touch {ran}"), HeldMessageOrigin.AGENT
    )
    await asyncio.sleep(1)

    assert not isinstance(held, SessionRecord)
    assert held.hold_reason is HeldReason.DIALOG
    assert "touch" not in await tmux("capture-pane", "-p", "-t", "s1")
    assert not ran.exists()


async def test_a_pane_that_is_gone_takes_no_message(
    runtime: SessionRuntime, tmux_server: Path
) -> None:
    await terminal_session(runtime, tmux_server, "sleep 1")

    async def gone() -> bool:
        return "s1" not in await tmux("list-sessions", "-F", "#{session_name}")

    await until(gone)
    held = await runtime.held.deliver("s1", message("hello"), HeldMessageOrigin.AGENT)

    assert not isinstance(held, SessionRecord)
    assert [r.text for r in runtime.storage.list_held_messages("s1")] == ["hello"]


async def test_an_agent_that_is_there_takes_the_message(
    runtime: SessionRuntime, tmux_server: Path
) -> None:
    await terminal_session(runtime, tmux_server, f"echo '{MARK} '; exec cat")
    await until(lambda: _shows(MARK))

    sent = await runtime.held.deliver("s1", message("hello"), HeldMessageOrigin.AGENT)

    assert isinstance(sent, SessionRecord)
    await until(lambda: _shows("hello"))


async def test_a_pane_with_no_input_box_is_looked_at_once(
    runtime: SessionRuntime, tmux_server: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await terminal_session(runtime, tmux_server, "echo loading; exec cat")
    await until(lambda: _shows("loading"))
    transport = runtime.transport_for(session)
    assert isinstance(transport, TmuxTransport)
    capture = transport.adapter.capture_snapshot
    looks: list[str] = []

    async def looked(target: str) -> str:
        looks.append(target)
        return await capture(target)

    monkeypatch.setattr(transport.adapter, "capture_snapshot", looked)

    # Whoever holds the message looks again; the send lock is not held for it.
    assert not await transport.input_reaches_agent(session)
    assert len(looks) == 1


@pytest.mark.parametrize("failure", ["missing", "failing"])
async def test_without_a_process_table_no_pane_takes_a_message(
    runtime: SessionRuntime,
    tmux_server: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: str,
) -> None:
    session = await terminal_session(runtime, tmux_server, f"echo '{MARK}'; exec cat")
    transport = runtime.transport_for(session)
    assert isinstance(transport, TmuxTransport)
    spawn = asyncio.create_subprocess_exec

    async def live(target: str) -> TmuxTarget:
        return TmuxTarget("s1", "0", "%0", "/", False, 123)

    async def without_ps(program: str, *args: str, **kwargs: Any) -> Any:
        if program != "ps":
            return await spawn(program, *args, **kwargs)
        if failure == "missing":
            raise FileNotFoundError(program)
        return await spawn("false", **kwargs)

    monkeypatch.setattr(transport.adapter, "describe_target", live)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", without_ps)

    with caplog.at_level(logging.WARNING):
        assert not await transport.input_reaches_agent(session)
        assert not await transport.input_reaches_agent(session)

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1


async def _shows(text: str) -> bool:
    return text in await tmux("capture-pane", "-p", "-t", "s1")
