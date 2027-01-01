"""The runtime's side of a fork of part of a conversation: what the new session
holds, what a failed fork leaves, and a fork waiting for its summary."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from test_claude_forking import Transcript, _basic
from test_runtime import (
    FakeClaudeAdapter,
    FakeCodexRuntimeAdapter,
    _claude_plugin,
    _codex_plugin,
    make_runtime,
    make_session,
)
from waypoint import fork_summaries
from waypoint.api import create_app
from waypoint.backends.base import CompactionSummary, ForkPlan
from waypoint.backends.claude_code.adapter import ClaudeSessionState
from waypoint.backends.claude_tty.byte_source import transcript_path
from waypoint.backends.codex.forking import CodexCut, CodexStart
from waypoint.backends.codex.plugin import CodexPlugin
from waypoint.events import (
    FORK_COMPACTED_AT_KEY,
    FORK_FAILED_METHOD,
    FORK_KEEPS_MORE_KEY,
    FORK_KEPT_THROUGH_KEY,
    FORK_ORIGIN_METHOD,
    FORK_SUMMARY_COMING_KEY,
    FORK_SUMMARY_METHOD,
    NOT_DELIVERED_KEY,
)
from waypoint.runtime import SessionRuntime
from waypoint.schemas import (
    EventKind,
    EventRecord,
    ForkCompactionOption,
    ForkFromSummary,
    ForkMessagesOption,
    ForkOptions,
    ForkSummaryOption,
    HeldMessageOrigin,
    SessionContextUsage,
    SessionForkRequest,
    SessionInputRequest,
    SessionStatus,
)
from waypoint.settings import Settings
from waypoint.storage import Storage


class _Adapter(FakeCodexRuntimeAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.forks: list[dict[str, Any]] = []
        self.seeded: list[Any] = []
        self.archived: list[str] = []
        self.compactions: list[str] = []
        self.interrupts: list[str] = []
        self.busy = False

    async def fork_session(self, *args: Any, **kwargs: Any) -> str:
        self.forks.append(kwargs)
        return "thread-forked"

    async def start_session(self, session_id: str, cwd: str, **kwargs: Any) -> str:
        return "thread-seeded"

    async def inject_items(self, session_id: str, items: Any) -> None:
        self.seeded.append(items)

    async def discard_session(self, session_id: str) -> None:
        self.archived.append(session_id)
        await self.terminate_session(session_id)

    def begin_compaction(self, session_id: str) -> None:
        if self.busy:
            raise RuntimeError("codex is already compacting this thread")

    async def interrupt(self, session_id: str) -> None:
        self.interrupts.append(session_id)

    def abandon_compaction(self, session_id: str) -> None:
        pass

    async def compact_thread(self, session_id: str, *, reserved: bool = False) -> None:
        self.compactions.append(session_id)


@pytest.fixture(autouse=True)
def _no_compaction_to_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reading a Codex thread starts its app server; a test with a summary to read
    stubs it on the plugin."""

    async def read(*args: Any) -> CompactionSummary | None:
        return None

    monkeypatch.setattr(CodexPlugin, "compaction_summary", read)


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
        source, SessionForkRequest(end={"kind": "through", "sequence": first})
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
    assert runtime.storage.list_held_messages(forked.id) == []
    assert runtime.storage.open_question_events(forked.id) == []
    assert forked.context_usage is None and forked.session_token_usage is None
    assert sorted(p.name for p in runtime.settings.sessions_dir.iterdir()) == sorted(
        [source, forked.id]
    )


@pytest.mark.asyncio
async def test_a_compaction_fork_shows_its_summary_above_what_was_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, storage, adapter, source = _setup(tmp_path)
    await _say(runtime, "first")
    await _agent(runtime, EventKind.AGENT_OUTPUT, "one", item_id="i1")
    kept = await _agent(runtime, EventKind.AGENT_OUTPUT, "tail", item_id="i2")
    await _say(runtime, "after")
    compacted_at = datetime(2026, 1, 1, tzinfo=UTC)
    _plan_fork(
        _codex_plugin(runtime),
        monkeypatch,
        ForkPlan(
            kind="compaction",
            sequences=frozenset({kept}),
            cut=CodexCut("turn-2"),
            summary="The summary.",
            compacted_at=compacted_at,
        ),
    )

    forked = await runtime.fork_session(
        source, SessionForkRequest(start={"kind": "compaction"})
    )

    events = _events(runtime, forked.id)
    assert [e.metadata.get("method") for e in events[:2]] == [
        FORK_ORIGIN_METHOD,
        FORK_SUMMARY_METHOD,
    ]
    assert events[0].metadata[FORK_COMPACTED_AT_KEY] == compacted_at.isoformat()
    assert events[1].text == "The summary."
    assert [e.text for e in events[2:]] == ["tail"]
    # The two notes take the places below what was kept.
    assert [e.sequence for e in events] == [kept - 2, kept - 1, kept]
    assert storage.next_sequence(forked.id) > events[-1].sequence
    assert forked.status == SessionStatus.IDLE


@pytest.mark.asyncio
async def test_an_event_of_the_new_session_takes_no_copied_sequence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, storage, adapter, source = _setup(tmp_path)
    await _say(runtime, "first")
    await _agent(runtime, EventKind.AGENT_OUTPUT, "one", item_id="i1")
    clone = storage.clone_events

    def say(session_id: str, text: str) -> None:
        storage.append_event(
            EventRecord(
                session_id=session_id,
                ts=datetime.now(UTC),
                kind=EventKind.SYSTEM_NOTE,
                text=text,
                metadata={},
                sequence=storage.next_sequence(session_id),
            )
        )

    def cloning(source_id: str, target_id: str, *args: Any) -> int:
        # What both agents say while the copy waits for its thread.
        say(source_id, "late in the source")
        say(source_id, "later in the source")
        say(target_id, "a warning")
        return clone(source_id, target_id, *args)

    monkeypatch.setattr(storage, "clone_events", cloning)

    forked = await runtime.fork_session(source)

    sequences = [event.sequence for event in _events(runtime, forked.id)]
    assert len(sequences) == len(set(sequences))


@pytest.mark.asyncio
async def test_a_failed_fork_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, storage, adapter, source = _setup(tmp_path)
    kept = runtime.attachments.save(
        source, data=b"kept", filename="a.txt", content_type=None
    )
    first = await _say(runtime, "first", attachments=[kept.model_dump(mode="json")])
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
            source, SessionForkRequest(end={"kind": "through", "sequence": first})
        )

    assert [s.id for s in storage.list_sessions()] == [source]
    assert [p.name for p in runtime.settings.sessions_dir.iterdir()] == [source]
    (archived,) = adapter.archived
    assert set(adapter.terminate_calls) == {archived}
    # What was copied before it failed is gone too.
    assert storage.list_events(archived) == []
    assert runtime.attachments.resolve(archived, kept.id) is None
    assert runtime.attachments.resolve(source, kept.id) is not None
    assert storage.sessions_to_purge() == []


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
            source, SessionForkRequest(end={"kind": "through", "sequence": 1})
        )

    assert excinfo.value.detail == "no such point"
    assert [s.id for s in storage.list_sessions()] == [source]
    assert adapter.forks == []


async def _summarizing_fork(
    runtime: SessionRuntime, adapter: _Adapter, focus: str = ""
) -> str:
    await _say(runtime, "first")
    forked = await runtime.fork_session(
        "sess", SessionForkRequest(start={"kind": "summary", "focus": focus})
    )
    await _until(lambda: adapter.compactions == [forked.id])
    return forked.id


def _noted(runtime: SessionRuntime, session_id: str, method: str) -> list[str]:
    return [
        e.text
        for e in _events(runtime, session_id)
        if e.metadata.get("method") == method
    ]


def _summary_reads(
    runtime: SessionRuntime,
    monkeypatch: pytest.MonkeyPatch,
    summary: str | None,
    *,
    earlier: str | None = None,
    late: int = 0,
) -> None:
    """Reads give ``earlier`` until the new summary is written, ``late`` reads
    after the compaction's note."""
    stale = [earlier] * (1 + late)

    async def read(*args: Any) -> CompactionSummary | None:
        text = stale.pop() if stale else summary
        return None if text is None else CompactionSummary(text)

    monkeypatch.setattr(_codex_plugin(runtime), "compaction_summary", read)
    monkeypatch.setattr(fork_summaries, "_READ_RETRY_SECONDS", (0.0,) * late)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("read", "noted"),
    [
        ("Fresh summary.", "Fresh summary."),
        (None, "The summary was made, but Waypoint could not read it."),
    ],
)
async def test_a_new_summary_is_noted_once_the_fork_has_compacted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    read: str | None,
    noted: str,
) -> None:
    runtime, storage, adapter, _ = _setup(tmp_path)
    _summary_reads(runtime, monkeypatch, read)
    forked = await _summarizing_fork(runtime, adapter, focus="the tests")

    # The fork knows the whole conversation, and takes none of its events.
    origin, command = _events(runtime, forked)[:2]
    assert (origin.text, origin.metadata[FORK_SUMMARY_COMING_KEY]) == (
        "Forked from “Session”",
        True,
    )
    assert command.text == "/compact"
    assert runtime.get_session(forked).status == SessionStatus.RUNNING
    assert _noted(runtime, forked, FORK_SUMMARY_METHOD) == []

    await runtime._record_system_event(
        forked, "Context compacted", status=SessionStatus.IDLE
    )

    await _until(lambda: _noted(runtime, forked, FORK_SUMMARY_METHOD) == [noted])
    assert _noted(runtime, forked, FORK_FAILED_METHOD) == []
    assert storage.list_held_messages(forked) == []


@pytest.mark.asyncio
async def test_the_earlier_compactions_summary_is_not_noted_as_the_new_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, _, adapter, _ = _setup(tmp_path)
    _summary_reads(runtime, monkeypatch, "New.", earlier="Old.", late=2)
    forked = await _summarizing_fork(runtime, adapter)

    await runtime._record_system_event(
        forked, "Context compacted", status=SessionStatus.IDLE
    )

    await _until(lambda: _noted(runtime, forked, FORK_SUMMARY_METHOD) == ["New."])
    [note] = [
        e
        for e in _events(runtime, forked)
        if e.metadata.get("method") == FORK_SUMMARY_METHOD
    ]
    # Shown in the summary view too.
    assert note.metadata["visibility"] == "important"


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

    await _until(lambda: bool(_noted(runtime, forked, FORK_FAILED_METHOD)))
    assert _noted(runtime, forked, FORK_FAILED_METHOD) == [
        "The summary could not be made: not enough messages to compact. This "
        "session knows the whole conversation of “Session”."
    ]
    await runtime.handle_input(forked, SessionInputRequest(text="hello"))
    assert adapter.inputs == [(forked, "hello")]


@pytest.mark.asyncio
@pytest.mark.parametrize("compacts", [True, False])
async def test_a_rest_before_the_compaction_starts_does_not_end_the_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, compacts: bool
) -> None:
    monkeypatch.setattr(fork_summaries, "_SETTLE_SECONDS", 0.05)
    runtime, storage, adapter, _ = _setup(tmp_path)
    _summary_reads(runtime, monkeypatch, "Fresh summary.")
    forked = await _summarizing_fork(runtime, adapter)

    await runtime._record_system_event(forked, "idle", status=SessionStatus.IDLE)
    await runtime._record_system_event(forked, "busy", status=SessionStatus.RUNNING)
    await asyncio.sleep(0.2)
    assert _noted(runtime, forked, FORK_FAILED_METHOD) == []
    assert _noted(runtime, forked, FORK_SUMMARY_METHOD) == []

    await runtime._record_system_event(
        forked,
        "Context compacted" if compacts else "Turn completed",
        status=SessionStatus.IDLE,
    )

    method = FORK_SUMMARY_METHOD if compacts else FORK_FAILED_METHOD
    await _until(lambda: len(_noted(runtime, forked, method)) == 1)


@pytest.mark.parametrize(
    ("note", "status", "metadata", "why"),
    [
        (
            "Message not delivered: a dialog opened first",
            None,
            {NOT_DELIVERED_KEY: 1},
            ": a dialog opened first",
        ),
        ("Session terminated", SessionStatus.EXITED, {}, ": the session ended"),
        (None, None, {}, ": it took too long"),
    ],
)
@pytest.mark.asyncio
async def test_a_summary_that_cannot_come_says_why(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    note: str | None,
    status: SessionStatus | None,
    metadata: dict[str, Any],
    why: str,
) -> None:
    if note is None:
        monkeypatch.setattr(fork_summaries, "SUMMARY_DEADLINE_SECONDS", 0.2)
    runtime, storage, adapter, _ = _setup(tmp_path)
    forked = await _summarizing_fork(runtime, adapter)

    if note is not None:
        await runtime._record_system_event(
            forked, note, status=status, metadata=metadata
        )

    await _until(lambda: _noted(runtime, forked, FORK_FAILED_METHOD) != [])
    assert _noted(runtime, forked, FORK_FAILED_METHOD) == [
        f"The summary could not be made{why}. This session knows the whole "
        "conversation of “Session”."
    ]


@pytest.mark.asyncio
async def test_a_stop_gives_up_the_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fork_summaries, "_SETTLE_SECONDS", 0.01)
    runtime, storage, adapter, _ = _setup(tmp_path)
    forked = await _summarizing_fork(runtime, adapter)

    await runtime.interrupt(forked)

    await _until(lambda: bool(_noted(runtime, forked, FORK_FAILED_METHOD)))
    (why,) = _noted(runtime, forked, FORK_FAILED_METHOD)
    assert "it was interrupted" in why


@pytest.mark.asyncio
async def test_a_command_the_agent_refuses_leaves_the_fork_and_says_why(
    tmp_path: Path,
) -> None:
    runtime, storage, adapter, _ = _setup(tmp_path)
    adapter.busy = True
    await _say(runtime, "first")

    forked = await runtime.fork_session(
        "sess", SessionForkRequest(start={"kind": "summary"})
    )

    assert _noted(runtime, forked.id, FORK_FAILED_METHOD) == [
        "The summary could not be made: codex is already compacting this thread. "
        "This session knows the whole conversation of “Session”."
    ]


@pytest.mark.asyncio
async def test_deleting_a_fork_stops_waiting_for_its_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, storage, adapter, source = _setup(tmp_path)
    forked = await _summarizing_fork(runtime, adapter)
    # So that only the delete can end the wait, not the note of the session's exit.
    monkeypatch.setattr(runtime.fork_summaries, "observe", lambda event: None)

    await runtime.delete(forked, force=True)

    assert not runtime.fork_summaries._tasks
    assert [s.id for s in storage.list_sessions()] == [source]


@pytest.mark.asyncio
async def test_a_failed_fork_leaves_the_sources_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, storage, adapter, source = _setup(tmp_path)
    storage.update_session(source, worktree_path=str(tmp_path / "worktree"))
    removed: list[str] = []
    monkeypatch.setattr(
        "waypoint.runtime.remove_worktree",
        lambda path, **kwargs: removed.append(path),
    )

    async def refuse(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(runtime, "record_fork_note", refuse)

    with pytest.raises(RuntimeError):
        await runtime.fork_session(source)

    assert removed == []
    assert [s.id for s in storage.list_sessions()] == [source]


@pytest.mark.asyncio
async def test_a_cancelled_request_does_not_stop_the_removal_of_a_failed_fork(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, storage, adapter, source = _setup(tmp_path)
    reached, release = asyncio.Event(), asyncio.Event()

    async def fail_later(*args: Any, **kwargs: Any) -> None:
        reached.set()
        await release.wait()
        raise RuntimeError("boom")

    monkeypatch.setattr(runtime, "record_fork_note", fail_later)
    request = asyncio.create_task(runtime.fork_session(source))
    await reached.wait()

    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    await asyncio.sleep(0.1)
    # The fork goes on without its request.
    assert runtime._forks and len(storage.list_sessions()) == 2
    release.set()

    await _until(lambda: [s.id for s in storage.list_sessions()] == [source])
    await _until(lambda: not runtime._forks)
    assert [p.name for p in runtime.settings.sessions_dir.iterdir()] == [source]


def _cloning(runtime: SessionRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stand in for the launch, which makes the session a clone would."""

    async def clone(session_id: str, overrides: Any) -> Any:
        source = runtime.get_session(session_id)
        runtime.storage.create_session(
            source.model_copy(update={"id": "cloned", "title": overrides.title})
        )
        # As a launch leaves its session: read, so a later note would show.
        return runtime._launched_read(runtime.get_session("cloned"))

    monkeypatch.setattr(runtime, "clone_session_launch", clone)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "points",
    [
        {"start": {"kind": "nothing"}},
        # The planner finds nothing before the point.
        {"end": {"kind": "before", "sequence": 1}},
    ],
)
async def test_a_fork_of_nothing_is_a_new_session_that_says_where_it_came_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, points: dict[str, Any]
) -> None:
    runtime, storage, adapter, source = _setup(tmp_path)
    storage.update_session(source, title="Notes (fork #2)")
    await _say(runtime, "first")
    _plan_fork(_codex_plugin(runtime), monkeypatch, ForkPlan(kind="nothing"))
    _cloning(runtime, monkeypatch)

    forked = await runtime.fork_session(source, SessionForkRequest(**points))

    assert forked.title == "Notes (fork #3)"
    [note] = _events(runtime, forked.id)
    assert note.text == "Forked from “Notes (fork #2)”"
    assert note.metadata["method"] == FORK_ORIGIN_METHOD
    assert note.metadata["visibility"] == "important"
    assert not forked.unread
    assert adapter.forks == []


@pytest.mark.asyncio
async def test_a_fork_of_nothing_that_cannot_be_noted_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, storage, _, source = _setup(tmp_path)
    _cloning(runtime, monkeypatch)

    async def refuse(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(runtime, "_record_system_event", refuse)

    with pytest.raises(RuntimeError):
        await runtime.fork_session(
            source, SessionForkRequest(start={"kind": "nothing"})
        )

    assert [s.id for s in storage.list_sessions()] == [source]


def test_a_fork_of_nothing_takes_no_end() -> None:
    with pytest.raises(ValidationError, match="takes no end"):
        SessionForkRequest(
            start={"kind": "nothing"}, end={"kind": "through", "sequence": 1}
        )


@pytest.mark.asyncio
async def test_a_fork_from_a_message_starts_a_thread_with_its_turns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, storage, adapter, source = _setup(tmp_path)
    await _say(runtime, "first")
    await _agent(runtime, EventKind.AGENT_OUTPUT, "one", item_id="i1")
    second = await _say(runtime, "second")
    reply = await _agent(runtime, EventKind.AGENT_OUTPUT, "two", item_id="i2")
    item = {"type": "message", "role": "user", "content": []}
    _plan_fork(
        _codex_plugin(runtime),
        monkeypatch,
        ForkPlan(
            kind="message",
            sequences=frozenset({second, reply}),
            cut=CodexStart((item,)),
            from_message="second",
        ),
    )

    forked = await runtime.fork_session(
        source, SessionForkRequest(start={"kind": "message", "sequence": second})
    )

    assert (adapter.seeded, adapter.forks) == ([(item,)], [])
    assert forked.transport_state["thread_id"] == "thread-seeded"
    events = _events(runtime, forked.id)
    assert [e.text for e in events] == [
        "Forked from “Session” · from “second”",
        "second",
        "two",
    ]
    # What was copied in is in no turn of the thread, so no message before the
    # next is offered to fork at.
    assert (storage.conversation_from(forked.id) or 0) > events[-1].sequence


@pytest.mark.asyncio
async def test_codex_offers_messages_from_where_its_thread_has_turns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, storage, adapter, source = _setup(tmp_path)
    plugin = _codex_plugin(runtime)

    async def takes(*args: Any) -> bool:
        return True

    monkeypatch.setattr(plugin, "_takes_a_cut", takes)
    session = runtime.get_session(source)
    assert (await plugin.fork_options(runtime, session)).messages == (
        ForkMessagesOption(from_sequence=1)
    )

    storage.set_conversation_from(source, 7)
    options = await plugin.fork_options(runtime, runtime.get_session(source))
    assert options.messages == ForkMessagesOption(from_sequence=7)


@pytest.mark.asyncio
async def test_a_new_summary_of_part_of_a_conversation_cuts_and_says_where(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fork_summaries, "_SETTLE_SECONDS", 0.01)
    runtime, storage, adapter, source = _setup(tmp_path)
    first = await _say(runtime, "first")
    await _say(runtime, "second")
    _plan_fork(
        _codex_plugin(runtime),
        monkeypatch,
        ForkPlan(
            kind="through",
            sequences=frozenset({first}),
            cut=CodexCut("turn-1"),
            through_message="first",
        ),
    )

    forked = await runtime.fork_session(
        source,
        SessionForkRequest(
            start={"kind": "summary"}, end={"kind": "through", "sequence": first}
        ),
    )
    await _until(lambda: adapter.compactions == [forked.id])

    assert adapter.forks[0]["last_turn_id"] == "turn-1"
    # None of the source's events, only the note and the command.
    origin, command = _events(runtime, forked.id)[:2]
    assert origin.text == "Forked from “Session” · up to “first”"
    assert command.text == "/compact"
    await runtime._record_system_event(
        forked.id, "Error: nothing to compact.", status=SessionStatus.IDLE
    )
    await _until(lambda: bool(_noted(runtime, forked.id, FORK_FAILED_METHOD)))
    assert _noted(runtime, forked.id, FORK_FAILED_METHOD) == [
        "The summary could not be made: nothing to compact. This session knows "
        "the conversation of “Session” up to “first”."
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "points",
    [
        {"start": {"kind": "message", "sequence": 1}},
        {"start": {"kind": "compaction"}},
        {"end": {"kind": "compaction"}},
        {"end": {"kind": "through", "sequence": 1}},
    ],
)
async def test_a_point_the_transport_does_not_take_is_refused_and_makes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, points: dict[str, Any]
) -> None:
    runtime, storage, adapter, source = _setup(tmp_path)
    # A transport that forks a whole conversation and no part of one.
    whole_only = SimpleNamespace(capabilities=_codex_plugin(runtime).capabilities)
    monkeypatch.setattr(runtime.registry, "plugin_for", lambda session: whole_only)

    with pytest.raises(HTTPException) as excinfo:
        await runtime.fork_session(source, SessionForkRequest(**points))

    assert excinfo.value.status_code == 409
    assert "cannot fork part of its conversation" in excinfo.value.detail
    assert await runtime.fork_options(source) == ForkOptions()
    assert [s.id for s in storage.list_sessions()] == [source]
    assert adapter.forks == []


class _ClaudeAdapter(FakeClaudeAdapter):
    def __init__(self) -> None:
        super().__init__()
        # The thread each native fork was asked to copy.
        self.forked_from: list[str | None] = []

    async def start_session(self, *args: Any, **kwargs: Any) -> str:
        self.forked_from.append(kwargs.get("fork_from_claude_session_id"))
        return args[2]


def _claude_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, transcript: Transcript
) -> tuple[SessionRuntime, _ClaudeAdapter, Path]:
    """A print-mode Claude session whose transcript holds ``transcript``."""

    async def no_completions(**_: Any) -> list[Any]:
        return []

    monkeypatch.setattr(
        "waypoint.backends.claude_code.plugin.list_claude_command_completions",
        no_completions,
    )
    runtime, storage, settings = make_runtime(tmp_path)
    adapter = _ClaudeAdapter()
    _claude_plugin(runtime).adapter = cast(Any, adapter)
    config, cwd = tmp_path / "config", tmp_path / "work"
    cwd.mkdir()
    session = make_session(
        settings,
        backend="claude_code",
        transport="claude_cli",
        thread_id="source-thread",
        launch_env={"CLAUDE_CONFIG_DIR": str(config)},
    )
    storage.create_session(session.model_copy(update={"cwd": str(cwd)}))
    path = transcript_path(str(cwd), "source-thread", str(config))
    path.parent.mkdir(parents=True)
    path.write_bytes(b"".join(transcript.lines()))
    return runtime, adapter, path


async def _claude_conversation(runtime: SessionRuntime) -> int:
    """The events of ``_basic``; returns the first message's sequence."""
    first = await _say(runtime, "one")
    await _agent(runtime, EventKind.AGENT_OUTPUT, "done", item_id="m2")
    await _say(runtime, "two")
    await _agent(runtime, EventKind.AGENT_OUTPUT, "ok", item_id="m3")
    return first


@pytest.mark.asyncio
async def test_a_print_mode_fork_cut_at_a_message_resumes_a_copy_that_ends_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript = _basic()
    runtime, adapter, path = _claude_setup(tmp_path, monkeypatch, transcript)
    whole = path.read_bytes()
    first = await _claude_conversation(runtime)

    forked = await runtime.fork_session(
        "sess", SessionForkRequest(end={"kind": "through", "sequence": first})
    )

    thread = forked.transport_state["thread_id"]
    copy = path.with_name(f"{thread}.jsonl")
    assert copy.read_bytes() == whole[: transcript.scan().ends[0]]
    assert path.read_bytes() == whole
    ((session_id, _, resumed, *_),) = adapter.restore_calls
    assert (session_id, resumed) == (forked.id, thread)
    assert adapter.forked_from == []


@pytest.mark.asyncio
async def test_a_failed_print_mode_fork_removes_its_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, adapter, path = _claude_setup(tmp_path, monkeypatch, _basic())
    first = await _claude_conversation(runtime)

    async def refuse(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(runtime, "record_fork_note", refuse)

    with pytest.raises(RuntimeError):
        await runtime.fork_session(
            "sess", SessionForkRequest(end={"kind": "through", "sequence": first})
        )

    assert list(path.parent.iterdir()) == [path]
    assert [s.id for s in runtime.storage.list_sessions()] == ["sess"]
    # Once by the plugin, and once more as the runtime removes the session.
    assert set(adapter.terminate_calls) == {adapter.restore_calls[0][0]}


@pytest.mark.asyncio
async def test_a_whole_print_mode_fork_resumes_a_copy_of_the_transcript(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, adapter, path = _claude_setup(tmp_path, monkeypatch, _basic())

    forked = await runtime.fork_session("sess")

    copy = path.with_name(f"{forked.transport_state['thread_id']}.jsonl")
    assert copy.read_bytes() == path.read_bytes()
    assert len(adapter.restore_calls) == 1 and adapter.forked_from == []


@pytest.mark.asyncio
async def test_a_whole_print_mode_fork_without_a_transcript_to_copy_is_native(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, adapter, path = _claude_setup(tmp_path, monkeypatch, _basic())
    path.unlink()

    await runtime.fork_session("sess")

    assert adapter.forked_from == ["source-thread"]
    assert adapter.restore_calls == []


@pytest.mark.asyncio
async def test_claude_offers_the_compaction_its_transcript_shows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript = _basic()
    transcript.compact("The summary.")
    runtime, _, _ = _claude_setup(tmp_path, monkeypatch, transcript)

    options = await runtime.fork_options("sess")

    stamp = next(
        r["timestamp"]
        for r in transcript.records
        if r.get("subtype") == "compact_boundary"
    )
    assert options.messages == ForkMessagesOption(from_sequence=1)
    assert options.compaction == ForkCompactionOption(
        at=datetime.fromisoformat(stamp), ends=True
    )
    assert options.summary == ForkSummaryOption(focus=True)


@pytest.mark.asyncio
async def test_claudes_summary_takes_the_focus_and_codexs_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude, _, _ = _claude_setup(tmp_path / "claude", monkeypatch, _basic())
    codex, _, _, _ = _setup(tmp_path / "codex")
    start = ForkFromSummary(kind="summary", focus="  the tests ")

    commands = [
        (await runtime._plan_fork(session, plugin, start, None))[1]
        for runtime in (claude, codex)
        for session in [runtime.get_session("sess")]
        for plugin in [runtime.registry.plugin_for(session)]
    ]

    assert commands == ["/compact the tests", "/compact"]


@pytest.mark.asyncio
async def test_the_api_says_what_an_older_codex_can_keep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(Settings(data_dir=tmp_path / "data"))
    context = app.state.context
    context.storage.create_session(make_session(context.settings))
    context.storage.append_event(
        EventRecord(
            session_id="sess",
            ts=datetime(2026, 1, 1, tzinfo=UTC),
            kind=EventKind.SYSTEM_NOTE,
            text="Context compacted",
            sequence=1,
        )
    )

    async def takes(*args: Any) -> bool:
        return False

    monkeypatch.setattr(_codex_plugin(context.runtime), "_takes_a_cut", takes)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/api/sessions/sess/fork-options",
            headers={"Authorization": f"Bearer {context.tokens.issue().token}"},
        )

    assert response.json() == {
        "messages": None,
        "compaction": {"at": "2026-01-01T00:00:00Z", "ends": False},
        "summary": {"focus": False},
    }


@pytest.mark.asyncio
async def test_no_message_is_offered_from_before_the_compaction_a_page_starts_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, _, _ = _claude_setup(tmp_path, monkeypatch, _basic())
    await _say(runtime, "kept")
    kept = await _agent(runtime, EventKind.AGENT_OUTPUT, "tail", item_id="i1")
    await runtime._record_system_event(
        "sess", "Forked from “A”", metadata={FORK_KEPT_THROUGH_KEY: kept}
    )

    options = await runtime.fork_options("sess")

    assert options.messages is not None
    assert options.messages.from_sequence == kept + 1


@pytest.mark.asyncio
async def test_a_clear_moves_a_print_mode_session_to_its_new_thread(
    tmp_path: Path,
) -> None:
    """Through the adapter the plugin itself builds."""
    runtime, storage, settings = make_runtime(tmp_path)
    storage.create_session(
        make_session(
            settings,
            backend="claude_code",
            transport="claude_cli",
            thread_id="source-thread",
        )
    )
    usage = SessionContextUsage(
        used_tokens=900, updated_at=datetime.now(UTC), source="claude_code"
    )
    storage.update_session("sess", context_usage=usage)
    adapter = _claude_plugin(runtime).adapter
    assert adapter is not None
    state = ClaudeSessionState(
        session_id="sess",
        cwd=str(tmp_path),
        process=cast(Any, SimpleNamespace()),
        claude_session_id="source-thread",
        stdout_task=asyncio.create_task(asyncio.sleep(0)),
        stderr_task=asyncio.create_task(asyncio.sleep(0)),
        wait_task=asyncio.create_task(asyncio.sleep(0)),
        context_usage_snapshot=usage,
    )
    adapter._sessions["sess"] = state
    before = await _say(runtime, "/clear")

    await adapter._dispatch(state, {"type": "conversation_reset"})
    await adapter._dispatch(
        state, {"type": "system", "subtype": "init", "session_id": "new-thread"}
    )

    session = runtime.get_session("sess")
    assert session.transport_state["thread_id"] == "new-thread"
    assert storage.conversation_from("sess") == before + 1
    assert session.context_usage is None and state.context_usage_snapshot is None


@pytest.mark.asyncio
async def test_a_new_summary_marks_what_the_fork_cannot_be_cut_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, storage, adapter, _ = _setup(tmp_path)

    async def read(*args: Any) -> CompactionSummary | None:
        compacted = any(e.text == "Context compacted" for e in _events(runtime, forked))
        return CompactionSummary("Sum", keeps_messages=True) if compacted else None

    forked = ""
    monkeypatch.setattr(_codex_plugin(runtime), "compaction_summary", read)
    forked = await _summarizing_fork(runtime, adapter)
    command = next(e for e in _events(runtime, forked) if e.text == "/compact")

    await runtime._record_system_event(
        forked, "Context compacted", status=SessionStatus.IDLE
    )
    await _until(lambda: _noted(runtime, forked, FORK_SUMMARY_METHOD) == ["Sum"])

    (summary,) = [
        e
        for e in _events(runtime, forked)
        if e.metadata.get("method") == FORK_SUMMARY_METHOD
    ]
    assert summary.metadata[FORK_KEPT_THROUGH_KEY] == command.sequence
    assert summary.metadata[FORK_KEEPS_MORE_KEY] is True
    assert storage.kept_through(forked) == command.sequence


@pytest.mark.asyncio
async def test_a_pane_that_rests_before_taking_the_command_is_waited_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fork_summaries, "_SETTLE_SECONDS", 0.05)
    runtime, _, _, source = _setup(tmp_path)
    _summary_reads(runtime, monkeypatch, "Sum")

    async def rest_then_take(session_id: str, request: SessionInputRequest) -> None:
        await runtime._record_system_event(
            session_id, "idle", status=SessionStatus.IDLE
        )
        # Taken, with the compaction still to start.
        await runtime._record_user_event(session_id, request.text, submit=True)

    monkeypatch.setattr(runtime, "handle_input", rest_then_take)
    await _say(runtime, "first")
    forked = (
        await runtime.fork_session(
            source, SessionForkRequest(start={"kind": "summary"})
        )
    ).id
    await asyncio.sleep(0.2)

    assert _noted(runtime, forked, FORK_FAILED_METHOD) == []
    await runtime._record_system_event(
        forked, "Context compacted", status=SessionStatus.IDLE
    )
    await _until(lambda: _noted(runtime, forked, FORK_SUMMARY_METHOD) == ["Sum"])


@pytest.mark.asyncio
async def test_forks_of_one_session_made_together_are_numbered_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, storage, _, source = _setup(tmp_path)
    plugin = _codex_plugin(runtime)
    fork = plugin.fork_session

    async def slow(*args: Any) -> Any:
        # As long as an agent takes, so that neither session is made yet.
        await asyncio.sleep(0.05)
        return await fork(*args)

    monkeypatch.setattr(plugin, "fork_session", slow)

    made = await asyncio.gather(
        runtime.fork_session(source), runtime.fork_session(source)
    )
    again = await runtime.fork_session(source)

    assert sorted(fork.title or "" for fork in [*made, again]) == [
        "Session (fork #1)",
        "Session (fork #2)",
        "Session (fork #3)",
    ]


@pytest.mark.asyncio
async def test_a_shutdown_ends_a_fork_under_way_and_removes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, storage, _, source = _setup(tmp_path)
    reached = asyncio.Event()

    async def never(*args: Any, **kwargs: Any) -> None:
        reached.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(runtime, "record_fork_note", never)
    request = asyncio.create_task(runtime.fork_session(source))
    await reached.wait()

    async with asyncio.timeout(5):
        await runtime.stop()

    with pytest.raises(asyncio.CancelledError):
        await request
    # The stop closed the runtime's own connection.
    left = Storage(storage.database_path).list_sessions()
    assert [s.id for s in left] == [source]
