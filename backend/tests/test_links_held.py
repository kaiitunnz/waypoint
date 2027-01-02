"""The held queue with a linked server's messages: none outlives its link."""

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from link_pair import FakeAgent
from waypoint.links.records import Incoming, Link
from waypoint.refusals import RefusalError
from waypoint.runtime import PreparedInput, SessionRuntime
from waypoint.schemas import (
    HeldMessageOrigin,
    HeldReason,
    PeerInputRequest,
    PeerSender,
    SessionInputRequest,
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
async def runtime(tmp_path: Path) -> AsyncIterator[SessionRuntime]:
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
    yield runtime
    await runtime.held.stop()


def link(
    runtime: SessionRuntime, server_id: str, name: str, reopen: bool = True
) -> None:
    incoming = Incoming(key_hash=server_id, reopen=reopen, since=datetime.now(UTC))
    runtime.storage.links.save(
        Link(server_id=server_id, name=name, incoming=incoming)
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


class Boxless(FakeAgent):
    """A pane that shows no input box the recogniser knows."""

    async def input_reaches_agent(self, session: SessionRecord) -> bool:
        return False


def use(
    runtime: SessionRuntime, monkeypatch: pytest.MonkeyPatch, agent: FakeAgent
) -> list[tuple[str, str]]:
    monkeypatch.setattr(runtime, "transport_for", lambda session: agent)
    return agent.handed


async def hold(
    runtime: SessionRuntime,
    request: SessionInputRequest,
    reason: HeldReason = HeldReason.DIALOG,
) -> None:
    await runtime.held._hold("s1", request, HeldMessageOrigin.AGENT, reason)


def reopens(runtime: SessionRuntime, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    reopened: list[str] = []

    async def reopen(session: SessionRecord) -> SessionRecord:
        reopened.append(session.id)
        return runtime.storage.update_session("s1", status=SessionStatus.IDLE)

    monkeypatch.setattr(runtime, "_reattach_session", reopen)
    return reopened


@pytest.mark.parametrize("reopen", [True, False])
async def test_a_session_that_ends_as_its_held_message_goes_out(
    runtime: SessionRuntime, monkeypatch: pytest.MonkeyPatch, reopen: bool
) -> None:
    link(runtime, PEER, "build-box", reopen)
    agent = FakeAgent()
    handed = use(runtime, monkeypatch, agent)
    reopened = reopens(runtime, monkeypatch)

    async def ends_as_it_is_probed(session: SessionRecord) -> bool:
        runtime.storage.update_session("s1", status=SessionStatus.EXITED)
        return False

    monkeypatch.setattr(agent, "input_blocked", ends_as_it_is_probed)
    await hold(runtime, message())
    await runtime.held._release_auto("s1")

    if reopen:
        # As a local agent's held message does.
        assert reopened == ["s1"] and handed == [("s1", "hello")]
        assert held_texts(runtime) == []
    else:
        assert reopened == [] and handed == []
        assert held_texts(runtime) == ["hello"]


async def test_a_send_waiting_its_turn_obeys_the_switch_as_it_is_then(
    runtime: SessionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    handed = use(runtime, monkeypatch, FakeAgent())
    reopened = reopens(runtime, monkeypatch)
    async with runtime.held._send_locks["s1"]:
        waiting = asyncio.create_task(
            runtime.held.deliver("s1", message(), HeldMessageOrigin.AGENT)
        )
        await asyncio.sleep(0)
        link(runtime, PEER, "build-box", reopen=False)
        runtime.storage.update_session("s1", status=SessionStatus.EXITED)

    with pytest.raises(RefusalError) as refused:
        await waiting

    assert refused.value.code == "link-session-ended"
    assert reopened == [] and handed == [] and held_texts(runtime) == []


async def test_the_humans_release_reopens_an_ended_session(
    runtime: SessionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    link(runtime, PEER, "build-box", reopen=False)
    handed = use(runtime, monkeypatch, FakeAgent())
    reopened = reopens(runtime, monkeypatch)
    await hold(runtime, message())
    runtime.storage.update_session("s1", status=SessionStatus.EXITED)

    await runtime.held.release_all("s1")

    assert reopened == ["s1"] and handed == [("s1", "hello")]


async def test_a_link_message_waiting_for_its_agent_holds_no_send_back(
    runtime: SessionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    handed = use(runtime, monkeypatch, Boxless())

    await runtime.held.deliver("s1", message("theirs"), HeldMessageOrigin.AGENT)
    await runtime.held.deliver(
        "s1", SessionInputRequest(text="scheduled"), HeldMessageOrigin.SCHEDULE
    )
    await runtime.held.deliver(
        "s1", SessionInputRequest(text="an agent's"), HeldMessageOrigin.AGENT
    )
    # Another link message keeps its place behind the one that waits.
    await runtime.held.deliver("s1", message("theirs too"), HeldMessageOrigin.AGENT)

    assert [text for _, text in handed] == ["scheduled", "an agent's"]
    assert held_texts(runtime) == ["theirs", "theirs too"]


async def test_a_send_passes_a_link_message_still_held_from_a_restore(
    runtime: SessionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    handed = use(runtime, monkeypatch, Boxless())
    await hold(runtime, message("theirs"), HeldReason.RESTORE)

    await runtime.held.deliver(
        "s1", SessionInputRequest(text="scheduled"), HeldMessageOrigin.SCHEDULE
    )

    assert [text for _, text in handed] == ["scheduled"]


async def test_the_drain_passes_a_link_message_that_waits_for_its_agent(
    runtime: SessionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    handed = use(runtime, monkeypatch, Boxless())
    await hold(runtime, message("theirs"))
    await hold(runtime, SessionInputRequest(text="mine"))
    await hold(runtime, message("theirs too"))

    await runtime.held._release_auto("s1")

    assert [text for _, text in handed] == ["mine"]
    assert held_texts(runtime) == ["theirs", "theirs too"]
