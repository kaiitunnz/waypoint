"""The held queue with a linked server's messages: none outlives its link."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from waypoint.links.records import Incoming, Link
from waypoint.refusals import RefusalError
from waypoint.runtime import PreparedInput, SessionRuntime
from waypoint.schemas import (
    HeldMessageOrigin,
    PeerInputRequest,
    PeerSender,
    SessionRecord,
    SessionSource,
    SessionStatus,
)
from waypoint.settings import Settings
from waypoint.storage import Storage
from waypoint.transports import InputBlockedError

PEER = "b" * 32
OTHER = "c" * 32


@pytest.fixture
def runtime(tmp_path: Path) -> SessionRuntime:
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    runtime = SessionRuntime(settings, Storage(settings.database_path))
    now = datetime.now(UTC)
    runtime.storage.create_session(
        SessionRecord(
            id="s1",
            backend="codex",
            source=SessionSource.MANAGED,
            transport="codex_app_server",
            title="Target",
            cwd="/tmp/project",
            status=SessionStatus.IDLE,
            created_at=now,
            updated_at=now,
            last_event_at=now,
            raw_log_path=str(tmp_path / "raw.log"),
            structured_log_path=str(tmp_path / "events.jsonl"),
        )
    )
    link(runtime, PEER, "build-box")
    return runtime


def link(runtime: SessionRuntime, server_id: str, name: str) -> None:
    runtime.storage.links.save(
        Link(
            server_id=server_id,
            name=name,
            incoming=Incoming(key_hash=server_id, read=True, since=datetime.now(UTC)),
        )
    )


def dispatches(
    runtime: SessionRuntime,
    monkeypatch: pytest.MonkeyPatch,
    during: Callable[[], Any] | None = None,
) -> list[str]:
    sent: list[str] = []

    async def fake_dispatch(prepared: PreparedInput) -> SessionRecord:
        if during is not None:
            during()
        sent.append(prepared.request.text)
        return prepared.session

    monkeypatch.setattr(runtime, "dispatch_input", fake_dispatch)
    return sent


def message(
    text: str = "hello", server_id: str = PEER, name: str = "build-box"
) -> PeerInputRequest:
    return PeerInputRequest(
        text=text, peer_sender=PeerSender(server_id=server_id, server_name=name)
    )


def held_texts(runtime: SessionRuntime) -> list[str]:
    return [record.text for record in runtime.storage.list_held_messages("s1")]


async def test_a_held_message_of_a_link_that_ended_is_not_released(
    runtime: SessionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = dispatches(runtime, monkeypatch)
    runtime.set_focus("s1", True)
    await runtime.held.deliver("s1", message(), HeldMessageOrigin.AGENT)
    assert held_texts(runtime) == ["hello"]

    runtime.storage.links.delete(PEER)
    await runtime.held.release_all("s1")

    assert sent == []
    assert held_texts(runtime) == []


async def test_a_message_waiting_its_turn_is_refused_once_the_link_ends(
    runtime: SessionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = dispatches(runtime, monkeypatch)
    lock = runtime.held._send_locks["s1"]
    async with lock:
        delivery = asyncio.create_task(
            runtime.held.deliver("s1", message(), HeldMessageOrigin.AGENT)
        )
        await asyncio.sleep(0)
        runtime.storage.links.delete(PEER)

    with pytest.raises(RefusalError) as refused:
        await delivery

    assert refused.value.code == "link-ended"
    assert sent == []
    assert held_texts(runtime) == []


async def test_a_message_the_link_ended_under_is_not_put_back(
    runtime: SessionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    def end_the_link_and_block() -> None:
        runtime.storage.links.delete(PEER)
        raise InputBlockedError()

    dispatches(runtime, monkeypatch, during=end_the_link_and_block)
    runtime.set_focus("s1", True)
    await runtime.held.deliver("s1", message(), HeldMessageOrigin.AGENT)

    with pytest.raises(InputBlockedError):
        await runtime.held.release_all("s1")

    assert held_texts(runtime) == []


async def test_dropping_a_server_takes_only_its_messages(
    runtime: SessionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    dispatches(runtime, monkeypatch)
    link(runtime, OTHER, "lab")
    runtime.set_focus("s1", True)
    await runtime.held.deliver("s1", message("theirs"), HeldMessageOrigin.AGENT)
    await runtime.held.deliver(
        "s1", message("other", OTHER, "lab"), HeldMessageOrigin.AGENT
    )
    assert runtime.storage.held_counts_by_server() == {PEER: 1, OTHER: 1}

    await runtime.held.drop_from(PEER)

    assert held_texts(runtime) == ["other"]
