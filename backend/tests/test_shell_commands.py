"""The shell-command action: ``POST /api/sessions/{id}/shell``, the protocol that
gates it, its capability flag and the event shape every agent maps to."""

from pathlib import Path

import pytest
from fastapi import HTTPException

from test_held import _build, _client, make_runtime, make_session
from waypoint.backends.base import ShellCommands, ShellOutputUnavailable
from waypoint.backends.events import (
    USER_SHELL_TOOL,
    user_shell_call,
    user_shell_result,
)
from waypoint.runtime import SessionRuntime
from waypoint.schemas import EventKind, SessionRecord, SessionStatus


class ShellTransport:
    """A transport that runs shell commands, fails with ``error``, and reads as
    blocked by a dialog while ``blocked`` is set."""

    is_structured = True

    def __init__(self, error: Exception | None = None) -> None:
        self.commands: list[tuple[str, str]] = []
        self.error = error
        self.blocked = False

    async def run_shell_command(self, session: SessionRecord, command: str) -> None:
        if self.error is not None:
            raise self.error
        self.commands.append((session.id, command))

    async def input_blocked(self, session: SessionRecord) -> bool:
        return self.blocked

    async def holds_unsubmitted_input(self, session: SessionRecord) -> bool:
        return False

    async def ready_for_input(self, session: SessionRecord) -> bool:
        return True

    def has_pending_approval(self, session: SessionRecord) -> bool:
        return False


class PlainTransport:
    """A transport that does not."""

    is_structured = True


def _session(runtime: SessionRuntime, status: SessionStatus | None = None) -> None:
    runtime.storage.create_session(make_session(runtime.settings, "s1"))
    if status is not None:
        runtime.storage.update_session("s1", status=status)


async def test_the_endpoint_hands_the_command_to_the_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, auth = _build(tmp_path)
    _session(runtime)
    transport = ShellTransport()
    monkeypatch.setattr(runtime, "transport_for", lambda session: transport)
    async with _client(app) as client:
        response = await client.post(
            "/api/sessions/s1/shell", json={"command": "ls -l | wc -l"}, headers=auth
        )
    assert response.status_code == 200
    assert response.json()["session"]["id"] == "s1"
    assert transport.commands == [("s1", "ls -l | wc -l")]
    # Recorded as the human's message, as a plain send of it is, with no status:
    # the agent's own stream records the command and moves the status.
    events = runtime.storage.list_events("s1")
    assert [(e.kind, e.text) for e in events] == [
        (EventKind.USER_INPUT, "!ls -l | wc -l")
    ]
    assert "status" not in events[0].metadata
    assert events[0].metadata["user_shell"] is True
    assert runtime.get_session("s1").status == SessionStatus.IDLE


async def test_a_session_whose_transport_runs_no_commands_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, auth = _build(tmp_path)
    _session(runtime)
    monkeypatch.setattr(runtime, "transport_for", lambda session: PlainTransport())
    async with _client(app) as client:
        response = await client.post(
            "/api/sessions/s1/shell", json={"command": "ls"}, headers=auth
        )
    assert response.status_code == 409
    assert "shell commands" in response.json()["detail"]
    assert runtime.storage.list_events("s1") == []


@pytest.mark.parametrize("command", ["", "   ", "\n\t"])
async def test_a_blank_command_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    app, runtime, auth = _build(tmp_path)
    _session(runtime)
    transport = ShellTransport()
    monkeypatch.setattr(runtime, "transport_for", lambda session: transport)
    async with _client(app) as client:
        response = await client.post(
            "/api/sessions/s1/shell", json={"command": command}, headers=auth
        )
    assert response.status_code == 422
    assert transport.commands == []


async def test_an_unknown_session_is_not_found(tmp_path: Path) -> None:
    app, _, auth = _build(tmp_path)
    async with _client(app) as client:
        response = await client.post(
            "/api/sessions/nope/shell", json={"command": "ls"}, headers=auth
        )
    assert response.status_code == 404


async def test_the_transport_error_reaches_the_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, auth = _build(tmp_path)
    _session(runtime)
    transport = ShellTransport(HTTPException(status_code=409, detail="a dialog"))
    monkeypatch.setattr(runtime, "transport_for", lambda session: transport)
    async with _client(app) as client:
        response = await client.post(
            "/api/sessions/s1/shell", json={"command": "ls"}, headers=auth
        )
    assert response.status_code == 409
    assert response.json()["detail"] == "a dialog"
    # The message stays in the transcript, with the reason the command did not run.
    events = runtime.storage.list_events("s1")
    assert [(e.kind, e.text) for e in events] == [
        (EventKind.USER_INPUT, "!ls"),
        (EventKind.SYSTEM_NOTE, "Command not run: a dialog"),
    ]
    # The note names the message it is about.
    assert events[1].metadata["user_shell_refused"] == events[0].sequence


async def test_any_failure_leaves_the_message_marked_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, auth = _build(tmp_path)
    _session(runtime)
    transport = ShellTransport(RuntimeError("the server did not start"))
    monkeypatch.setattr(runtime, "transport_for", lambda session: transport)
    async with _client(app) as client:
        with pytest.raises(RuntimeError):
            await client.post(
                "/api/sessions/s1/shell", json={"command": "ls"}, headers=auth
            )
    events = runtime.storage.list_events("s1")
    assert [(e.kind, e.text) for e in events] == [
        (EventKind.USER_INPUT, "!ls"),
        (
            EventKind.SYSTEM_NOTE,
            "Command not run: the agent could not take the command",
        ),
    ]
    assert events[1].metadata["user_shell_refused"] == events[0].sequence


async def test_a_command_whose_output_cannot_be_seen_was_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, auth = _build(tmp_path)
    _session(runtime)
    transport = ShellTransport(ShellOutputUnavailable("its output is unavailable"))
    monkeypatch.setattr(runtime, "transport_for", lambda session: transport)
    async with _client(app) as client:
        response = await client.post(
            "/api/sessions/s1/shell", json={"command": "ls"}, headers=auth
        )
    # It went to the agent, so the call is not an error and the note is not a refusal.
    assert response.status_code == 200
    events = runtime.storage.list_events("s1")
    assert [(e.kind, e.text) for e in events] == [
        (EventKind.USER_INPUT, "!ls"),
        (EventKind.SYSTEM_NOTE, "Command sent: its output is unavailable"),
    ]
    assert events[1].metadata["user_shell_unseen"] == events[0].sequence
    assert "user_shell_refused" not in events[1].metadata


@pytest.mark.parametrize("status", [SessionStatus.EXITED, SessionStatus.ERROR])
async def test_an_exited_session_is_reattached_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: SessionStatus
) -> None:
    app, runtime, auth = _build(tmp_path)
    _session(runtime, status)
    transport = ShellTransport()
    monkeypatch.setattr(runtime, "transport_for", lambda session: transport)
    order: list[str] = []

    async def reattach(session: SessionRecord) -> SessionRecord:
        order.append("reattach")
        return runtime.storage.update_session(session.id, status=SessionStatus.IDLE)

    async def run(session: SessionRecord, command: str) -> None:
        order.append("run")

    monkeypatch.setattr(runtime, "_reattach_session", reattach)
    monkeypatch.setattr(transport, "run_shell_command", run)
    async with _client(app) as client:
        response = await client.post(
            "/api/sessions/s1/shell", json={"command": "ls"}, headers=auth
        )
    assert response.status_code == 200
    assert order == ["reattach", "run"]


def test_the_flag_is_set_exactly_for_the_transports_that_run_commands(
    tmp_path: Path,
) -> None:
    """A plugin offers shell commands in the catalog exactly when its transport
    implements the protocol, so a client never offers one the server refuses."""
    runtime = make_runtime(tmp_path)
    offered = set()
    for plugin in runtime.registry.all():
        transport = runtime._transports[plugin.transport_id]
        assert plugin.capabilities.supports_shell_commands == isinstance(
            transport, ShellCommands
        ), plugin.id
        if plugin.capabilities.supports_shell_commands:
            offered.add(plugin.id)
    assert offered == {"claude_tty", "codex", "opencode"}


def test_a_command_is_a_call_and_result_pair_of_one_item() -> None:
    text, call = user_shell_call("i1", "ls -l", "x.call", cwd="/work")
    assert text == "$ ls -l"
    assert call["tool_name"] == USER_SHELL_TOOL
    assert call["item_id"] == call["tool_use_id"] == "i1"
    assert call["tool_input"] == {"command": "ls -l", "cwd": "/work"}
    assert "status" not in call

    output, result = user_shell_result(
        "i1",
        "boom\n",
        "x.result",
        ended=True,
        is_error=True,
        exit_code=2,
        duration_ms=40,
    )
    assert output == "boom\n"
    assert result["tool_name"] == USER_SHELL_TOOL
    assert result["item_id"] == "i1"
    assert result["ended"] is True and result["is_error"] is True
    assert (result["exit_code"], result["duration_ms"]) == (2, 40)
    assert "status" not in result

    _, bare = user_shell_result("i1", "", "x.result", ended=True)
    assert "exit_code" not in bare and "is_error" not in bare
    assert "duration_ms" not in bare
    _, piece = user_shell_result("i1", "x", "x.delta", ended=False)
    assert "ended" not in piece and "is_error" not in piece
    _, no_cwd = user_shell_call("i1", "ls", "x.call")
    assert no_cwd["tool_input"] == {"command": "ls"}
