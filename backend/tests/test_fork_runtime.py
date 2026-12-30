"""The runtime's side of a fork of part of a conversation: what the new session
holds, what a failed fork leaves, and a fork waiting for its summary."""

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import HTTPException

from test_runtime import (
    FakeCodexRuntimeAdapter,
    _codex_plugin,
    make_runtime,
    make_session,
)
from waypoint import fork_summaries
from waypoint.backends.base import ForkPlan
from waypoint.backends.codex.forking import CodexCut
from waypoint.events import (
    FORK_FAILED_METHOD,
    FORK_ORIGIN_METHOD,
    FORK_SUMMARY_METHOD,
)
from waypoint.runtime import SessionRuntime
from waypoint.schemas import (
    EventKind,
    EventRecord,
    HeldMessageOrigin,
    SessionForkRequest,
    SessionInputRequest,
    SessionStatus,
)
from waypoint.storage import Storage


class _Adapter(FakeCodexRuntimeAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.forks: list[dict[str, Any]] = []
        self.archived: list[str] = []
        self.compactions: list[str] = []

    async def fork_session(self, *args: Any, **kwargs: Any) -> str:
        self.forks.append(kwargs)
        return "thread-forked"

    async def archive_thread(self, session_id: str) -> None:
        self.archived.append(session_id)

    def begin_compaction(self, session_id: str) -> None:
        pass

    def abandon_compaction(self, session_id: str) -> None:
        pass

    async def compact_thread(self, session_id: str, *, reserved: bool = False) -> None:
        self.compactions.append(session_id)


def _setup(
    tmp_path: Path,
) -> tuple[SessionRuntime, Storage, _Adapter, str]:
    runtime, storage, settings = make_runtime(tmp_path)
    settings.write_structured_log = True
    adapter = _Adapter()
    _codex_plugin(runtime).adapter = cast(Any, adapter)
    storage.create_session(make_session(settings))
    return runtime, storage, adapter, "sess"


async def _say(runtime: SessionRuntime, text: str, **metadata: Any) -> int:
    event = await runtime._record_user_event(
        "sess", text, submit=True, extra_metadata=metadata or None
    )
    return event.sequence


async def _agent(
    runtime: SessionRuntime, kind: EventKind, text: str, **metadata: Any
) -> int:
    await runtime._emit_adapter_event(
        "sess", kind, text, metadata, SessionStatus.RUNNING
    )
    return runtime.storage.max_sequence("sess")


def _events(runtime: SessionRuntime, session_id: str) -> list[EventRecord]:
    return runtime.storage.list_events(session_id)


async def _until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


def _plan_fork(plugin: Any, monkeypatch: pytest.MonkeyPatch, plan: ForkPlan) -> None:
    async def planned(*args: Any) -> ForkPlan:
        return plan

    monkeypatch.setattr(plugin, "plan_fork", planned)


@pytest.mark.asyncio
async def test_a_cut_fork_holds_only_what_it_keeps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, storage, adapter, source = _setup(tmp_path)
    kept_file = runtime.attachments.save(
        source, data=b"kept", filename="a.txt", content_type=None
    )
    later_file = runtime.attachments.save(
        source, data=b"later", filename="b.txt", content_type=None
    )
    first = await _say(
        runtime, "first", attachments=[kept_file.model_dump(mode="json")]
    )
    reply = await _agent(runtime, EventKind.AGENT_OUTPUT, "one", item_id="i1")
    await _say(runtime, "second", attachments=[later_file.model_dump(mode="json")])
    await _agent(
        runtime,
        EventKind.APPROVAL_REQUEST,
        "Approve?",
        approval_id="ap1",
    )
    await runtime.held.deliver(
        source, SessionInputRequest(text="queued"), HeldMessageOrigin.AGENT
    )
    Path(runtime.get_session(source).raw_log_path).write_text("raw of the source")
    _plan_fork(
        _codex_plugin(runtime),
        monkeypatch,
        ForkPlan(
            kind="through",
            sequences=frozenset({first, reply}),
            cut=CodexCut("turn-1"),
            through_message="first",
        ),
    )

    forked = await runtime.fork_session(
        source, SessionForkRequest(keep={"kind": "through", "sequence": first})
    )

    events = _events(runtime, forked.id)
    assert [(e.text, e.sequence) for e in events[:2]] == [
        ("first", first),
        ("one", reply),
    ]
    assert events[2].text == "Forked from “Session” · up to “first”"
    assert events[2].metadata["method"] == FORK_ORIGIN_METHOD
    assert len(events) == 3
    assert events[2].sequence > reply
    assert adapter.forks[0]["last_turn_id"] == "turn-1"
    # The files of what it keeps, and nothing of the rest.
    assert runtime.attachments.resolve(forked.id, kept_file.id) is not None
    assert runtime.attachments.resolve(forked.id, later_file.id) is None
    runtime._close_structured_log(forked.id)
    structured = Path(forked.structured_log_path).read_text().splitlines()
    assert len(structured) == 3 and "second" not in "".join(structured)
    assert Path(forked.raw_log_path).read_text() == ""
    assert forked.status == SessionStatus.IDLE
    assert forked.pending_summary is None and not forked.summarizing
    assert runtime.storage.list_held_messages(forked.id) == []
    assert runtime.storage.open_question_events(forked.id) == []
    assert forked.context_usage is None and forked.session_token_usage is None
    assert sorted(p.name for p in runtime.settings.sessions_dir.glob(forked.id)) == [
        forked.id
    ]


@pytest.mark.asyncio
async def test_a_compaction_fork_shows_its_summary_above_what_was_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, storage, adapter, source = _setup(tmp_path)
    await _say(runtime, "first")
    await _agent(runtime, EventKind.AGENT_OUTPUT, "one", item_id="i1")
    kept = await _agent(runtime, EventKind.AGENT_OUTPUT, "tail", item_id="i2")
    await _say(runtime, "after")
    _plan_fork(
        _codex_plugin(runtime),
        monkeypatch,
        ForkPlan(
            kind="compaction",
            sequences=frozenset({kept}),
            cut=CodexCut("turn-2"),
            summary="The summary.",
        ),
    )

    forked = await runtime.fork_session(
        source, SessionForkRequest(keep={"kind": "compaction"})
    )

    events = _events(runtime, forked.id)
    assert [e.metadata.get("method") for e in events[:2]] == [
        FORK_ORIGIN_METHOD,
        FORK_SUMMARY_METHOD,
    ]
    assert events[1].text == "The summary."
    assert [e.text for e in events[2:]] == ["tail"]
    assert [e.sequence for e in events] == sorted(e.sequence for e in events)
    assert events[0].sequence >= 1
    assert storage.next_sequence(forked.id) > events[-1].sequence
    assert forked.status == SessionStatus.IDLE


@pytest.mark.asyncio
async def test_a_failed_fork_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, storage, adapter, source = _setup(tmp_path)
    first = await _say(runtime, "first")
    _plan_fork(
        _codex_plugin(runtime),
        monkeypatch,
        ForkPlan(kind="through", sequences=frozenset({first}), cut=CodexCut("turn-1")),
    )

    async def refuse(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(runtime, "record_fork_note", refuse)

    with pytest.raises(RuntimeError):
        await runtime.fork_session(
            source, SessionForkRequest(keep={"kind": "through", "sequence": first})
        )

    assert [s.id for s in storage.list_sessions()] == [source]
    assert [p.name for p in runtime.settings.sessions_dir.iterdir()] == [source]
    (archived,) = adapter.archived
    assert set(adapter.terminate_calls) == {archived}


@pytest.mark.asyncio
async def test_a_point_that_cannot_be_honoured_makes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, storage, adapter, source = _setup(tmp_path)
    plugin = _codex_plugin(runtime)

    async def refuse(*args: Any) -> ForkPlan:
        raise HTTPException(status_code=409, detail="no such point")

    monkeypatch.setattr(plugin, "plan_fork", refuse)

    with pytest.raises(HTTPException) as excinfo:
        await runtime.fork_session(
            source, SessionForkRequest(keep={"kind": "through", "sequence": 1})
        )

    assert excinfo.value.detail == "no such point"
    assert [s.id for s in storage.list_sessions()] == [source]
    assert adapter.forks == []


async def _summarizing_fork(
    runtime: SessionRuntime, adapter: _Adapter, focus: str = ""
) -> str:
    await _say(runtime, "first")
    forked = await runtime.fork_session(
        "sess", SessionForkRequest(keep={"kind": "summary", "focus": focus})
    )
    await _until(lambda: adapter.compactions == [forked.id])
    return forked.id


@pytest.mark.asyncio
async def test_sends_wait_for_a_new_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, storage, adapter, _ = _setup(tmp_path)

    async def summary(*args: Any) -> str:
        return "Fresh summary."

    monkeypatch.setattr(_codex_plugin(runtime), "compaction_summary", summary)
    forked = await _summarizing_fork(runtime, adapter, focus="the tests")

    assert runtime.get_session(forked).summarizing
    # The fork knows the whole conversation, and takes none of its events.
    assert [e.text for e in _events(runtime, forked)][:2] == [
        "Forked from “Session”",
        "/compact",
    ]
    with pytest.raises(HTTPException) as excinfo:
        await runtime.handle_input(forked, SessionInputRequest(text="hello"))
    assert excinfo.value.status_code == 409
    held = await runtime.held.deliver(
        forked, SessionInputRequest(text="from a peer"), HeldMessageOrigin.AGENT
    )
    assert adapter.inputs == []

    await runtime._record_system_event(
        forked, "Context compacted", status=SessionStatus.IDLE
    )
    await _until(lambda: not runtime.get_session(forked).summarizing)

    cards = [
        e
        for e in _events(runtime, forked)
        if e.metadata.get("method") == FORK_SUMMARY_METHOD
    ]
    assert [c.text for c in cards] == ["Fresh summary."]
    await _until(lambda: adapter.inputs == [(forked, "from a peer")])
    assert storage.list_held_messages(forked) == []
    assert held.id


@pytest.mark.asyncio
async def test_a_turn_that_ends_without_the_compaction_fails_the_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fork_summaries, "_SETTLE_SECONDS", 0.01)
    runtime, storage, adapter, _ = _setup(tmp_path)
    forked = await _summarizing_fork(runtime, adapter)

    await runtime._record_system_event(
        forked,
        "Error: Not enough messages to compact.",
        status=SessionStatus.IDLE,
    )
    await _until(lambda: not runtime.get_session(forked).summarizing)

    (failed,) = [
        e
        for e in _events(runtime, forked)
        if e.metadata.get("method") == FORK_FAILED_METHOD
    ]
    assert failed.text == (
        "The summary could not be made: not enough messages to compact. This "
        "session knows the whole conversation of “Session”."
    )
    await runtime.handle_input(forked, SessionInputRequest(text="hello"))
    assert adapter.inputs == [(forked, "hello")]


@pytest.mark.asyncio
async def test_a_stop_gives_up_the_summary(tmp_path: Path) -> None:
    runtime, storage, adapter, _ = _setup(tmp_path)
    forked = await _summarizing_fork(runtime, adapter)

    await runtime.fork_summaries.interrupted(forked)

    assert not runtime.get_session(forked).summarizing
    assert any("it was interrupted" in e.text for e in _events(runtime, forked))
