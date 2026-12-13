"""A shell command another session sends goes the way that session's messages
go: a focused target, or one on a dialog, holds it until it can run."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from test_held import _build, _client, make_session
from waypoint.runtime import SessionRuntime
from waypoint.schemas import (
    EventKind,
    HeldMessageOrigin,
    HeldMessageRecord,
    HeldReason,
    SessionRecord,
)


class Transport:
    """A transport that runs shell commands and can be blocked by a dialog."""

    is_structured = True

    def __init__(self) -> None:
        self.commands: list[tuple[str, str]] = []
        self.blocked = False

    async def run_shell_command(self, session: SessionRecord, command: str) -> None:
        self.commands.append((session.id, command))

    async def input_blocked(self, session: SessionRecord) -> bool:
        return self.blocked

    async def holds_unsubmitted_input(self, session: SessionRecord) -> bool:
        return False

    async def ready_for_input(self, session: SessionRecord) -> bool:
        return True

    def has_pending_approval(self, session: SessionRecord) -> bool:
        return False


def _setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, focus: bool = False
) -> tuple[object, SessionRuntime, dict[str, str], Transport]:
    app, runtime, auth = _build(tmp_path)
    runtime.storage.create_session(make_session(runtime.settings, "s1", focus=focus))
    runtime.storage.create_session(make_session(runtime.settings, "peer"))
    transport = Transport()
    monkeypatch.setattr(runtime, "transport_for", lambda session: transport)
    return app, runtime, auth, transport


async def _shell(client, auth, command: str = "ls", sender: str | None = "peer"):
    body = {"command": command}
    if sender:
        body["sender_session_id"] = sender
    return await client.post("/api/sessions/s1/shell", json=body, headers=auth)


async def test_a_command_from_a_session_runs_at_once_and_names_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, auth, transport = _setup(tmp_path, monkeypatch)
    async with _client(app) as client:
        response = await _shell(client, auth)
    assert response.status_code == 200
    assert "held_message" not in response.json()
    assert transport.commands == [("s1", "ls")]
    (message,) = runtime.storage.list_events("s1")
    assert (message.kind, message.text) == (EventKind.USER_INPUT, "!ls")
    assert message.metadata["user_shell"] is True
    assert message.metadata["sender_session_id"] == "peer"
    assert message.metadata["sender_title"] == "Focused"


async def test_the_humans_own_command_has_no_sender(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, auth, transport = _setup(tmp_path, monkeypatch, focus=True)
    async with _client(app) as client:
        response = await _shell(client, auth, sender=None)
    # Focus holds a session's messages, not the human's own.
    assert response.status_code == 200
    assert transport.commands == [("s1", "ls")]
    (message,) = runtime.storage.list_events("s1")
    assert "sender_session_id" not in message.metadata


async def test_focus_holds_a_command_from_a_session_until_it_is_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, auth, transport = _setup(tmp_path, monkeypatch, focus=True)
    async with _client(app) as client:
        response = await _shell(client, auth, "make test")
        held = response.json()["held_message"]
        # A command, held like a message, with its sender; nothing ran or showed.
        assert (held["shell"], held["text"], held["origin"]) == (
            True,
            "make test",
            "agent",
        )
        assert held["sender_session_id"] == "peer"
        assert held["hold_reason"] == "focus"
        assert transport.commands == []
        assert runtime.storage.list_events("s1") == []
        listed = await client.get("/api/sessions/s1/held-messages", headers=auth)
        assert [m["id"] for m in listed.json()["held_messages"]] == [held["id"]]

        released = await client.post(
            f"/api/held-messages/{held['id']}/release", headers=auth
        )
    assert released.status_code == 200
    assert transport.commands == [("s1", "make test")]
    (message,) = runtime.storage.list_events("s1")
    assert (message.text, message.metadata["sender_session_id"]) == (
        "!make test",
        "peer",
    )
    assert runtime.storage.list_held_messages("s1") == []


async def test_a_held_command_can_be_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, auth, transport = _setup(tmp_path, monkeypatch, focus=True)
    async with _client(app) as client:
        held = (await _shell(client, auth)).json()["held_message"]
        cancelled = await client.delete(
            f"/api/held-messages/{held['id']}", headers=auth
        )
    assert cancelled.status_code == 204
    assert runtime.storage.list_held_messages("s1") == []
    assert transport.commands == [] and runtime.storage.list_events("s1") == []


async def test_a_dialog_holds_a_command_until_it_clears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, auth, transport = _setup(tmp_path, monkeypatch)
    transport.blocked = True
    async with _client(app) as client:
        held = (await _shell(client, auth)).json()["held_message"]
    assert held["hold_reason"] == HeldReason.DIALOG
    assert transport.commands == [] and runtime.storage.list_events("s1") == []

    transport.blocked = False
    runtime.held.kick("s1")
    for _ in range(100):
        if transport.commands:
            break
        await asyncio.sleep(0.02)
    assert transport.commands == [("s1", "ls")]
    assert runtime.storage.list_held_messages("s1") == []


async def test_a_session_that_runs_no_commands_refuses_a_held_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, auth, _ = _setup(tmp_path, monkeypatch, focus=True)
    monkeypatch.setattr(runtime, "transport_for", lambda session: object())
    async with _client(app) as client:
        response = await _shell(client, auth)
    # Refused now, not when a hold ends.
    assert response.status_code == 409
    assert runtime.storage.list_held_messages("s1") == []


async def _stranded_command(runtime: SessionRuntime) -> None:
    now = datetime.now(UTC)
    runtime.storage.create_held_message(
        HeldMessageRecord(
            id="h1",
            session_id="s1",
            origin=HeldMessageOrigin.AGENT,
            sender_session_id="peer",
            shell=True,
            text="make",
            created_at=now,
            hold_reason=HeldReason.UNSENT,
            stranded_at=now - timedelta(seconds=5),
        )
    )


async def test_a_command_left_in_the_input_is_dropped_once_the_human_submits_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, runtime, _, _ = _setup(tmp_path, monkeypatch)
    await _stranded_command(runtime)

    # The input holds `!make`, so a plain message `make` is not this command.
    runtime.held.drop_submitted("s1", datetime.now(UTC), lambda text: text == "make")
    await asyncio.sleep(0.05)
    assert [r.id for r in runtime.storage.list_held_messages("s1")] == ["h1"]

    runtime.held.drop_submitted("s1", datetime.now(UTC), lambda text: text == "!make")
    await asyncio.sleep(0.05)
    assert runtime.storage.list_held_messages("s1") == []


async def test_a_held_command_for_a_session_that_stopped_running_commands_is_noted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, auth, _ = _setup(tmp_path, monkeypatch, focus=True)
    async with _client(app) as client:
        held = (await _shell(client, auth)).json()["held_message"]
        # Its interface changed while it was held.
        monkeypatch.setattr(runtime, "transport_for", lambda session: object())
        released = await client.post(
            f"/api/held-messages/{held['id']}/release", headers=auth
        )
    assert released.status_code == 409
    assert runtime.storage.list_held_messages("s1") == []
    (note,) = runtime.storage.list_events("s1")
    assert note.kind == EventKind.SYSTEM_NOTE
    assert note.text == (
        "Command not run: this session does not run shell commands (`ls`)"
    )
