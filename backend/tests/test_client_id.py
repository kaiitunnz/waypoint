"""``client_id``: recorded on the message it came with, and sent once."""

from pathlib import Path

import pytest
from fastapi import HTTPException

from test_held import (
    BlockingTransport,
    _build,
    _client,
    blocking_runtime,
    make_session,
)
from test_shell_commands import ShellTransport
from waypoint.schemas import SessionInputRequest


async def test_a_repeated_shell_command_runs_once_and_is_named_on_its_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, runtime, auth = _build(tmp_path)
    runtime.storage.create_session(make_session(runtime.settings, "s1"))
    transport = ShellTransport()
    monkeypatch.setattr(runtime, "transport_for", lambda session: transport)
    async with _client(app) as client:
        for _ in range(2):
            response = await client.post(
                "/api/sessions/s1/shell",
                json={"command": "date", "client_id": "m-1"},
                headers=auth,
            )
            assert response.status_code == 200
    assert transport.commands == [("s1", "date")]
    events = runtime.storage.list_events("s1")
    assert [event.metadata.get("client_id") for event in events] == ["m-1"]


async def test_a_repeated_message_is_sent_once_and_carries_its_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, _ = blocking_runtime(tmp_path, monkeypatch)
    sent: list[str] = []

    class Sending(BlockingTransport):
        async def send_input(self, session, text, attachments=None) -> None:
            sent.append(text)

    transport = Sending()
    monkeypatch.setattr(runtime, "transport_for", lambda session: transport)
    request = SessionInputRequest(text="hi", client_id="m-1")
    await runtime.handle_input("s1", request)
    await runtime.handle_input("s1", request)
    await runtime.handle_input("s1", SessionInputRequest(text="hi", client_id="m-2"))

    assert sent == ["hi", "hi"]
    events = runtime.storage.list_events("s1")
    assert [event.metadata.get("client_id") for event in events] == ["m-1", "m-2"]


@pytest.mark.parametrize(
    "error, reason",
    [
        (RuntimeError("pipe closed"), "the agent could not take the message"),
        (HTTPException(500, "the agent stopped"), "the agent stopped"),
    ],
)
async def test_a_send_that_fails_marks_its_message_not_delivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception, reason: str
) -> None:
    runtime, _ = blocking_runtime(tmp_path, monkeypatch)

    class Failing(BlockingTransport):
        async def send_input(self, session, text, attachments=None) -> None:
            raise error

    transport = Failing()
    monkeypatch.setattr(runtime, "transport_for", lambda session: transport)
    with pytest.raises(type(error)):
        await runtime.handle_input("s1", SessionInputRequest(text="hi"))

    message, note = runtime.storage.list_events("s1")
    assert note.text == f"Message not delivered: {reason}"
    assert note.metadata["not_delivered"] == message.sequence
