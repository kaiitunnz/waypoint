"""claude_tty follows its claude process onto a copy of the thread, and re-points a
session whose conversation went on in a copy while Waypoint was not tailing."""

import asyncio
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from claude_tty_transcripts import FedSource
from waypoint.backends.claude_code.thread_copies import (
    CopyRead,
    CopyWatch,
    copy_hops,
    newest_copy_hops,
)
from waypoint.backends.claude_code.threads import encode_project_dir
from waypoint.backends.claude_tty import plugin as plugin_mod
from waypoint.backends.claude_tty import tailer as tailer_mod
from waypoint.backends.claude_tty.byte_source import (
    ClaudeTranscriptSource,
    LocalTranscriptByteSource,
    RemoteClaudeTranscriptByteSource,
    TranscriptRead,
)
from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin
from waypoint.backends.claude_tty.tailer import TranscriptTailer
from waypoint.backends.transcript_fs_remote import CopyCandidate, ThreadLineage
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.schemas import (
    EventKind,
    SessionRecord,
    SessionSource,
    SessionStatus,
)

P = "11111111-1111-1111-1111-111111111111"
C = "22222222-2222-2222-2222-222222222222"
D = "33333333-3333-3333-3333-333333333333"
OTHER = "44444444-4444-4444-4444-444444444444"
CWD = "/repo/app"
PID = 4321


# ── pure helpers ─────────────────────────────────────────────────────────────

LINEAGE_C = ((P, "branch"), (P, "fork"))
LINEAGE_D = ((P, "branch"), (P, "fork"), (C, "branch"), (C, "fork"))


def test_hops_from_a_copy_of_a_copy_pass_through_the_middle_copy() -> None:
    assert copy_hops(LINEAGE_C, P, C) == [C]
    assert copy_hops(LINEAGE_D, P, D) == [C, D]
    assert copy_hops(LINEAGE_D, C, D) == [D]


def test_hops_refuse_what_is_not_a_followed_copy_of_the_thread() -> None:
    fork = ((P, "branch"), (P, "fork"), (C, "fork"))
    assert copy_hops(fork, P, D) == []
    assert copy_hops(((P, "clear"),), P, D) == []
    assert copy_hops(LINEAGE_D, OTHER, D) == []
    assert copy_hops((), P, D) == []


def test_hops_refuse_a_chain_with_an_unfollowed_edge_in_the_middle() -> None:
    # P was /cleared into C and C branched into D: the first edge is not followed.
    through_clear = ((P, "clear"), (C, "branch"), (C, "fork"))
    assert copy_hops(through_clear, P, D) == []
    assert copy_hops(through_clear, C, D) == [D]


class _Tree:
    """The copies each thread has, each written after its parent."""

    def __init__(self, tree: dict[str, list[tuple[str, float]]]) -> None:
        self.tree = tree

    def find_copy_successors(self, parent: str) -> list[CopyCandidate]:
        return [CopyCandidate(i, m) for i, m in self.tree.get(parent, [])]


def _never(_: str) -> bool:
    return False


async def test_the_newest_written_member_wins_through_a_chain() -> None:
    tree = _Tree({P: [(C, 2)], C: [(D, 3)]})
    assert await newest_copy_hops(tree, P, _never) == [C, D]


async def test_a_thread_with_no_newer_copy_stays() -> None:
    # The finder returns only copies written after their parent.
    assert await newest_copy_hops(_Tree({}), P, _never) == []


async def test_sibling_copies_pick_the_newest_and_owned_ones_are_skipped() -> None:
    tree = _Tree({P: [(D, 4), (C, 2)]})
    assert await newest_copy_hops(tree, P, _never) == [D]
    assert await newest_copy_hops(tree, P, lambda thread: thread == D) == [C]


# ── the tailer reads a copy's own records ────────────────────────────────────


def _session(
    *,
    status: SessionStatus = SessionStatus.IDLE,
    thread_id: str = P,
    launch_env: dict[str, str] | None = None,
    launch_target_id: str | None = None,
) -> SessionRecord:
    now = datetime.now(UTC)
    return SessionRecord(
        id="s1",
        backend="claude_code",
        source=SessionSource.MANAGED,
        transport="claude_tty",
        title="t",
        cwd=CWD,
        status=status,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/tmp/raw.log",
        structured_log_path="/tmp/events.jsonl",
        transport_state={
            "thread_id": thread_id,
            "tmux_session": "s1",
            "tmux_window": "0",
            "tmux_pane": "%0",
            "pid": PID,
            "launch_args": ["--resume", thread_id],
        },
        launch_env=launch_env or {},
        launch_target_id=launch_target_id,
    )


def _jsonl(*records: dict[str, Any]) -> bytes:
    return b"".join(json.dumps(r).encode() + b"\n" for r in records)


def _turn(text: str, *, tag: str | None = None) -> list[dict[str, Any]]:
    extra = {"forkedFrom": {"sessionId": tag}} if tag else {}
    return [
        {"type": "user", "message": {"content": text}, **extra},
        {
            "type": "assistant",
            "message": {
                "id": f"m-{text}",
                "model": "claude-sonnet-4-5",
                "content": [{"type": "text", "text": f"re {text}"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
            **extra,
        },
    ]


def _header(thread: str, parent: str) -> dict[str, Any]:
    return {
        "type": "derived-from",
        "sessionId": thread,
        "sessions": [{"id": parent, "via": "branch"}],
    }


def _runtime() -> MagicMock:
    runtime = MagicMock()
    runtime.storage.get_session.return_value = _session()
    runtime._emit_adapter_event = AsyncMock()
    runtime.update_session_fields = AsyncMock()
    runtime.publish_token_usage_record = AsyncMock()
    runtime._record_system_event = AsyncMock()
    return runtime


def _texts(runtime: MagicMock) -> list[str]:
    return [
        call.args[2]
        for call in runtime._emit_adapter_event.call_args_list
        if call.args[1] is EventKind.AGENT_OUTPUT
    ]


async def test_a_copy_tailer_emits_only_the_records_after_its_own_lineage() -> None:
    runtime = _runtime()
    source = FedSource()
    tailer = TranscriptTailer("s1", source, runtime, MagicMock(), copy_thread=C)
    assert tailer.catching_up
    # An untagged compaction boundary and a tagged turn precede the lineage.
    source.feed(
        _jsonl(
            {
                "type": "system",
                "subtype": "compact_boundary",
                "compactMetadata": {"trigger": "manual"},
            },
            *_turn("old", tag=P),
            _header(C, P),
        )
    )
    await tailer._drain()
    assert runtime._emit_adapter_event.await_count == 0

    source.feed(_jsonl(*_turn("new"), *_turn("stray", tag=P), *_turn("later")))
    await tailer._drain()

    assert _texts(runtime) == ["re new", "re later"]


async def test_a_copy_tailer_ignores_another_threads_lineage_record() -> None:
    runtime = _runtime()
    source = FedSource()
    tailer = TranscriptTailer("s1", source, runtime, MagicMock(), copy_thread=C)
    # A byte copy of another transcript carries that transcript's record.
    source.feed(_jsonl(_header(OTHER, P), *_turn("old", tag=P)))

    await tailer._drain()

    assert _texts(runtime) == []


async def test_earlier_hops_are_replayed_before_the_tip() -> None:
    runtime = _runtime()
    hop, tip = FedSource(), FedSource()
    hop.feed(_jsonl(*_turn("p", tag=P), _header(C, P), *_turn("in-c")))
    tip.feed(_jsonl(*_turn("in-c", tag=C), _header(D, C), *_turn("in-d")))
    tailer = TranscriptTailer(
        "s1", tip, runtime, MagicMock(), copy_thread=D, replay_hops=[(C, hop)]
    )
    tailer.stop()

    await tailer.run()

    assert _texts(runtime) == ["re in-c", "re in-d"]
    assert not tailer.catching_up
    calls = [(c.args[2], c.args[4]) for c in runtime._emit_adapter_event.call_args_list]
    tip_at = [text for text, _ in calls].index("re in-d")
    # The copy passed through sets no status, the one reached does.
    assert all(status is None for _, status in calls[:tip_at])
    assert any(status is not None for _, status in calls[tip_at:])


async def test_quiet_history_sets_no_status_until_new_records() -> None:
    runtime = _runtime()
    source = FedSource()
    tailer = TranscriptTailer(
        "s1", source, runtime, MagicMock(), copy_thread=C, quiet_history=True
    )
    source.feed(_jsonl(_header(C, P), *_turn("history")))
    await tailer._drain()
    assert _texts(runtime) == ["re history"]
    # The reply and the turn's end, neither setting a status.
    assert {c.args[4] for c in runtime._emit_adapter_event.call_args_list} == {None}
    assert not [
        c for c in runtime.update_session_fields.call_args_list if "status" in c.kwargs
    ]

    source.feed(_jsonl(*_turn("live")))
    await tailer._drain()

    statuses = [c.args[4] for c in runtime._emit_adapter_event.call_args_list]
    assert any(status is not None for status in statuses)


class _ChunkedSource(FedSource):
    """A file read a few bytes per call, as a remote source reads it."""

    def __init__(self, data: bytes, chunk: int) -> None:
        super().__init__()
        self._data, self._chunk = data, chunk

    def read_from(
        self, offset: int, *, metadata_only: bool = False, force: bool = False
    ) -> TranscriptRead:
        data = b"" if metadata_only else self._data[offset : offset + self._chunk]
        return TranscriptRead(
            observed=True, data=data, size=len(self._data), identity=(1, 1)
        )


def _copy_file(count: int) -> bytes:
    turns = [r for i in range(count) for r in _turn(f"t{i}")]
    return _jsonl(*_turn("old", tag=P), _header(C, P), *turns)


async def test_a_copy_tailer_is_catching_up_until_it_has_read_to_the_end() -> None:
    runtime = _runtime()
    data = _copy_file(4)
    tailer = TranscriptTailer(
        "s1", _ChunkedSource(data, 300), runtime, MagicMock(), copy_thread=C
    )
    assert tailer.catching_up

    await tailer._drain()
    assert tailer.catching_up and len(data) > 300

    await tailer._catch_up()
    assert not tailer.catching_up
    assert _texts(runtime) == [f"re t{i}" for i in range(4)]


async def test_a_stopped_copy_tailer_still_reads_the_whole_copy() -> None:
    runtime = _runtime()
    tailer = TranscriptTailer(
        "s1", _ChunkedSource(_copy_file(4), 300), runtime, MagicMock(), copy_thread=C
    )
    tailer.stop()

    await tailer.run()

    assert _texts(runtime) == [f"re t{i}" for i in range(4)]
    assert not tailer.catching_up


async def test_a_tailer_on_a_missing_copy_stops_without_waiting_for_it() -> None:
    source = MagicMock()
    source.read_from.return_value = TranscriptRead(observed=False)
    tailer = TranscriptTailer("s1", source, _runtime(), MagicMock(), copy_thread=C)
    tailer.stop()

    await asyncio.wait_for(tailer.run(), 2)


# ── the registry tick ────────────────────────────────────────────────────────


class _FakeTailer:
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.catching_up = False

    def stop(self) -> None: ...

    async def run(self) -> None: ...


class _Store:
    def __init__(self, session: SessionRecord, others: list[SessionRecord]) -> None:
        self.session = session
        self.others = others

    def get_session(self, session_id: str) -> SessionRecord | None:
        return self.session

    def list_sessions(self) -> list[SessionRecord]:
        return [self.session, *self.others]


def _tick_runtime(
    session: SessionRecord, others: list[SessionRecord] | None = None
) -> MagicMock:
    runtime = MagicMock()
    store = _Store(session, others or [])
    runtime.storage = store
    runtime._find_launch_target.return_value = None

    async def update(session_id: str, **updates: Any) -> SessionRecord:
        store.session = store.session.model_copy(update=updates)
        return store.session

    runtime.update_session_fields = AsyncMock(side_effect=update)
    runtime.questions.close_open = AsyncMock()
    runtime._record_system_event = AsyncMock()
    return runtime


@pytest.fixture
def plugin(monkeypatch: pytest.MonkeyPatch) -> ClaudeTtyPlugin:
    monkeypatch.setattr(plugin_mod, "TranscriptTailer", _FakeTailer)
    return ClaudeTtyPlugin()


def _old_tailer(plugin: ClaudeTtyPlugin) -> asyncio.Task[None]:
    task = asyncio.create_task(asyncio.sleep(3600))
    plugin._tailers["s1"] = plugin_mod._TailerRun(MagicMock(), task)
    return task


def _source(live: str | None, lineage: ThreadLineage | None) -> MagicMock:
    source = MagicMock()
    source.live_thread_id.return_value = live
    source.thread_lineage.return_value = lineage
    source._built = []
    return source


async def test_the_tick_follows_a_process_that_moved_onto_a_copy(
    plugin: ClaudeTtyPlugin,
) -> None:
    runtime = _tick_runtime(_session())
    old = _old_tailer(plugin)
    source = _source(C, ThreadLineage(1.0, True, LINEAGE_C))

    assert (
        await plugin.follow_process_thread(
            runtime, runtime.storage.session, source, CopyWatch()
        )
        is True
    )

    source.live_thread_id.assert_called_once_with(PID, "%0")
    state = runtime.storage.session.transport_state
    assert state["thread_id"] == C and state["pid"] == PID
    new: Any = plugin._tailers["s1"].tailer
    assert new.kwargs["start_at_end"] is False
    assert new.kwargs["copy_thread"] == C and not new.kwargs["replay_hops"]
    assert runtime.storage.session.context_usage is None
    runtime._record_system_event.assert_awaited_once()
    old.cancel()


async def test_the_tick_walks_a_chain_through_the_middle_copy(
    plugin: ClaudeTtyPlugin,
) -> None:
    runtime = _tick_runtime(_session())
    old = _old_tailer(plugin)
    source = _source(D, ThreadLineage(1.0, True, LINEAGE_D))

    assert await plugin.follow_process_thread(
        runtime, runtime.storage.session, source, CopyWatch()
    )

    new: Any = plugin._tailers["s1"].tailer
    assert new.kwargs["copy_thread"] == D
    assert [hop for hop, _ in new.kwargs["replay_hops"]] == [C]
    # Each source reads its own thread's transcript.
    assert new.kwargs["replay_hops"][0][1]._path.name == f"{C}.jsonl"
    assert new.kwargs["source"]._path.name == f"{D}.jsonl"
    old.cancel()


@pytest.mark.parametrize("live", [None, P])
async def test_the_tick_does_nothing_while_the_process_is_on_its_thread(
    plugin: ClaudeTtyPlugin, live: str | None
) -> None:
    runtime = _tick_runtime(_session())
    old = _old_tailer(plugin)
    source = _source(live, None)

    assert not await plugin.follow_process_thread(
        runtime, runtime.storage.session, source, CopyWatch()
    )

    source.thread_lineage.assert_not_called()
    old.cancel()


async def test_only_a_source_that_follows_live_is_asked_where_its_process_is() -> None:
    local = LocalTranscriptByteSource(CWD, P, None)
    remote = RemoteClaudeTranscriptByteSource(
        MagicMock(),
        "s1",
        P,
        SshLaunchTargetConfig(id="r", name="R", ssh_destination="h"),
        None,
    )

    def moves(source: Any) -> object:
        tailer = TranscriptTailer("s1", source, _runtime(), MagicMock())
        return tailer._moves

    assert isinstance(local, ClaudeTranscriptSource)
    assert isinstance(remote, ClaudeTranscriptSource)
    assert moves(local) is local
    assert moves(remote) is None
    assert moves(FedSource()) is None


async def test_the_tailer_loop_asks_the_plugin_where_its_process_is(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(tailer_mod, "_POLL_INTERVAL", 0.005)
    monkeypatch.setattr(tailer_mod, "_REGISTRY_CHECK_INTERVAL", 0.02)
    runtime = _runtime()
    source = LocalTranscriptByteSource(CWD, P, str(tmp_path))
    plugin = MagicMock()
    tailer = TranscriptTailer("s1", source, runtime, plugin)
    calls: list[tuple[Any, ...]] = []

    async def follow(*args: Any) -> bool:
        calls.append(args)
        if len(calls) < 3:
            return False
        tailer.stop()  # what a swap does to the tailer that asked
        return True

    plugin.follow_process_thread = follow

    await asyncio.wait_for(tailer.run(), 5)

    assert len(calls) == 3
    asked_runtime, session, asked_source, watch = calls[0]
    assert asked_runtime is runtime and session.id == "s1"
    assert asked_source is source and watch is tailer._copy_watch


async def test_the_tick_rejects_a_lineage_that_is_not_a_followed_copy_once(
    plugin: ClaudeTtyPlugin,
) -> None:
    runtime = _tick_runtime(_session())
    old = _old_tailer(plugin)
    fork = ThreadLineage(1.0, True, ((P, "branch"), (P, "fork"), (C, "fork")))
    source = _source(D, fork)
    watch = CopyWatch()

    assert not await plugin.follow_process_thread(
        runtime, runtime.storage.session, source, watch
    )
    assert not await plugin.follow_process_thread(
        runtime, runtime.storage.session, source, watch
    )

    source.thread_lineage.assert_called_once_with(D)
    old.cancel()


async def test_the_tick_does_not_take_a_thread_another_session_runs_on(
    plugin: ClaudeTtyPlugin,
) -> None:
    other = _session(thread_id=C).model_copy(update={"id": "s2"})
    runtime = _tick_runtime(_session(), [other])
    old = _old_tailer(plugin)
    source = _source(C, ThreadLineage(1.0, True, LINEAGE_C))
    watch = CopyWatch()

    assert not await plugin.follow_process_thread(
        runtime, runtime.storage.session, source, watch
    )

    runtime.update_session_fields.assert_not_called()
    assert C in watch.rejected
    old.cancel()


async def test_the_tick_does_not_take_a_copy_through_a_thread_another_session_runs_on(
    plugin: ClaudeTtyPlugin,
) -> None:
    other = _session(thread_id=C).model_copy(update={"id": "s2"})
    runtime = _tick_runtime(_session(), [other])
    old = _old_tailer(plugin)
    source = _source(D, ThreadLineage(1.0, True, LINEAGE_D))

    assert not await plugin.follow_process_thread(
        runtime, runtime.storage.session, source, CopyWatch()
    )

    runtime.update_session_fields.assert_not_called()
    old.cancel()


async def test_the_tick_gives_up_on_a_thread_that_holds_no_copied_records(
    plugin: ClaudeTtyPlugin,
) -> None:
    # A /resume onto an ordinary thread: it has no lineage to wait for.
    runtime = _tick_runtime(_session())
    old = _old_tailer(plugin)
    source = _source(OTHER, ThreadLineage(1.0, False, None))
    watch = CopyWatch()

    for _ in range(3):
        assert not await plugin.follow_process_thread(
            runtime, runtime.storage.session, source, watch
        )

    source.thread_lineage.assert_called_once_with(OTHER)
    assert OTHER in watch.rejected and not watch.retry
    old.cancel()


async def test_the_tick_retries_a_missing_lineage_with_backoff(
    plugin: ClaudeTtyPlugin, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _tick_runtime(_session())
    old = _old_tailer(plugin)
    source = _source(C, ThreadLineage(1.0, True, None))
    watch = CopyWatch()
    clock = [100.0]
    monkeypatch.setattr(plugin_mod, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    assert not await plugin.follow_process_thread(
        runtime, runtime.storage.session, source, watch
    )
    clock[0] += 1
    assert not await plugin.follow_process_thread(
        runtime, runtime.storage.session, source, watch
    )
    assert source.thread_lineage.call_count == 1  # inside the wait

    clock[0] += 2
    assert not await plugin.follow_process_thread(
        runtime, runtime.storage.session, source, watch
    )
    assert source.thread_lineage.call_count == 2
    assert watch.retry[C][1] == 4.0  # the wait doubles

    source.thread_lineage.return_value = ThreadLineage(1.0, True, LINEAGE_C)
    clock[0] += 5
    assert await plugin.follow_process_thread(
        runtime, runtime.storage.session, source, watch
    )
    old.cancel()


async def test_the_tick_gives_up_on_a_lineage_that_never_arrives(
    plugin: ClaudeTtyPlugin, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _tick_runtime(_session())
    old = _old_tailer(plugin)
    source = _source(C, ThreadLineage(1.0, None, None))
    watch = CopyWatch()
    clock = [0.0]
    monkeypatch.setattr(plugin_mod, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    for _ in range(12):
        clock[0] += 100
        assert not await plugin.follow_process_thread(
            runtime, runtime.storage.session, source, watch
        )

    assert C in watch.rejected
    assert source.thread_lineage.call_count == 7  # 2 4 8 16 32 60 s, then it stops
    old.cancel()


async def test_the_tick_follows_a_copy_whose_head_shows_no_copied_record_yet(
    plugin: ClaudeTtyPlugin,
) -> None:
    # The first prompt lay past the head the lookup read, so `copied` is unknown.
    runtime = _tick_runtime(_session())
    old = _old_tailer(plugin)
    source = _source(C, ThreadLineage(1.0, None, LINEAGE_C))

    assert await plugin.follow_process_thread(
        runtime, runtime.storage.session, source, CopyWatch()
    )
    old.cancel()


async def test_the_tick_yields_to_a_relaunch_during_its_lookup(
    plugin: ClaudeTtyPlugin,
) -> None:
    runtime = _tick_runtime(_session())
    old = _old_tailer(plugin)
    source = _source(C, ThreadLineage(1.0, True, LINEAGE_C))

    def relaunch(thread_id: str) -> ThreadLineage:
        runtime.storage.session = _session(thread_id=OTHER)
        return ThreadLineage(1.0, True, LINEAGE_C)

    source.thread_lineage.side_effect = relaunch

    assert not await plugin.follow_process_thread(
        runtime, runtime.storage.session, source, CopyWatch()
    )

    runtime.update_session_fields.assert_not_called()
    old.cancel()


async def test_a_tailer_started_by_a_follow_is_stopped_not_cancelled(
    plugin: ClaudeTtyPlugin,
) -> None:
    done = asyncio.Event()
    finished = False

    async def run() -> None:
        nonlocal finished
        await done.wait()
        finished = True

    tailer = MagicMock()
    tailer.catching_up = True
    tailer.stop.side_effect = done.set
    plugin._tailers["s1"] = plugin_mod._TailerRun(tailer, asyncio.create_task(run()))

    await plugin._cancel_tailer("s1")

    tailer.stop.assert_called_once_with()
    assert finished


async def test_a_settled_tailer_is_cancelled_at_once(plugin: ClaudeTtyPlugin) -> None:
    tailer = MagicMock()
    tailer.catching_up = False
    task = asyncio.create_task(asyncio.sleep(3600))
    plugin._tailers["s1"] = plugin_mod._TailerRun(tailer, task)

    await plugin._cancel_tailer("s1")

    tailer.stop.assert_not_called()
    assert task.cancelled()


# ── restore and relaunch resolve the copy ────────────────────────────────────


def _stamp(path: Path, mtime: float) -> Path:
    os.utime(path, (mtime, mtime))
    return path


def _write(path: Path, records: list[dict[str, Any]], mtime: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_jsonl(*records))
    return _stamp(path, mtime)


def _copy_records(thread: str, parent: str) -> list[dict[str, Any]]:
    tag = {"forkedFrom": {"sessionId": parent}}
    return [
        {"type": "session-owner", "sessionId": thread},
        {"type": "user", "message": {"content": "old"}, **tag},
        {
            "type": "derived-from",
            "sessionId": thread,
            "sessions": [
                {"id": parent, "via": "branch"},
                {"id": parent, "via": "fork"},
            ],
        },
        {"type": "user", "message": {"content": "in the copy"}},
    ]


def _config(tmp_path: Path, *, copy_age: float = 60.0) -> Path:
    """A config dir with thread P written an hour ago and its copy C after."""
    project = tmp_path / "projects" / encode_project_dir(CWD)
    now = time.time()
    _write(
        project / f"{P}.jsonl",
        [{"type": "user", "message": {"content": "hi"}}],
        now - 3600,
    )
    _write(project / f"{C}.jsonl", _copy_records(C, P), now - copy_age)
    return tmp_path


def _registry(config: Path, thread: str, *, tmux: str = "s1:@0.%0") -> None:
    sessions = config / "sessions"
    sessions.mkdir(exist_ok=True)
    (sessions / f"{PID}.json").write_text(
        json.dumps({"sessionId": thread, "tmux": tmux})
    )


def _restore_runtime(
    session: SessionRecord, others: list[SessionRecord] | None = None
) -> MagicMock:
    target = MagicMock(session="s-new", window="0", pane="%9", pane_pid=123)
    runtime = MagicMock()
    runtime.tmux.kill_session = AsyncMock()
    runtime.tmux.start_managed_session = AsyncMock(return_value=target)
    runtime.tmux.pipe_output = AsyncMock()
    runtime.tmux.resize_window = AsyncMock()
    runtime._find_launch_target.return_value = None
    runtime._command_for_backend.return_value = ["claude"]
    runtime._record_system_event = AsyncMock()
    runtime.update_session_fields = AsyncMock()
    runtime.drop_pending_approval = AsyncMock()
    runtime.storage.list_sessions.return_value = others or []
    runtime.get_session.return_value = session
    return runtime


def _stubbed(plugin: ClaudeTtyPlugin) -> list[dict[str, Any]]:
    started: list[dict[str, Any]] = []

    def start(
        runtime: Any, session_id: str, thread_id: str, cwd: str, **kwargs: Any
    ) -> None:
        started.append({"thread_id": thread_id, **kwargs})

    plugin._start_tailer = start  # type: ignore[method-assign]
    plugin._spawn_rate_limit_watcher = MagicMock()  # type: ignore[method-assign]
    plugin._cancel_tailer = AsyncMock()  # type: ignore[method-assign]
    return started


def _in(config: Path, **kwargs: Any) -> SessionRecord:
    return _session(launch_env={"CLAUDE_CONFIG_DIR": str(config)}, **kwargs)


async def test_boot_restore_follows_a_live_process_onto_its_copy(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    _registry(config, C)
    session = _in(config)
    runtime = _restore_runtime(session)
    plugin = ClaudeTtyPlugin()
    started = _stubbed(plugin)

    await plugin.restore_session(runtime, session)

    (tailer,) = started
    assert tailer["thread_id"] == C and tailer["start_at_end"] is False
    assert tailer["copy"] == CopyRead(C)
    written = runtime.update_session_fields.await_args.kwargs
    assert written["transport_state"]["thread_id"] == C
    assert written["transport_state"]["pid"] == PID


async def test_boot_restore_leaves_a_process_on_its_own_thread_even_if_another_copy_exists(
    tmp_path: Path,
) -> None:
    # A copy another process made: the registry says this pane still writes P.
    config = _config(tmp_path)
    _registry(config, P)
    session = _in(config)
    runtime = _restore_runtime(session)
    plugin = ClaudeTtyPlugin()
    started = _stubbed(plugin)

    await plugin.restore_session(runtime, session)

    assert started == [
        {
            "thread_id": P,
            "start_at_end": True,
            "config_dir": str(config),
            "launch_target": None,
            "copy": None,
        }
    ]
    runtime.update_session_fields.assert_not_called()


async def test_boot_restore_ignores_a_registry_entry_of_another_pane(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    _registry(config, C, tmux="other:@3.%7")
    session = _in(config)
    runtime = _restore_runtime(session)
    plugin = ClaudeTtyPlugin()
    started = _stubbed(plugin)

    await plugin.restore_session(runtime, session)

    assert started[0]["thread_id"] == P and started[0]["start_at_end"] is True


async def test_exited_reattach_resumes_the_copy_and_reads_its_own_records(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    session = _in(config, status=SessionStatus.EXITED)
    runtime = _restore_runtime(session)
    plugin = ClaudeTtyPlugin()
    started = _stubbed(plugin)

    await plugin.restore_session(runtime, session)

    assert runtime._command_for_backend.call_args.args[1][:2] == ["--resume", C]
    stored = runtime.storage.update_session.call_args.kwargs["transport_state"]
    assert stored["thread_id"] == C
    (tailer,) = started
    assert tailer["thread_id"] == C and tailer["start_at_end"] is False
    assert tailer["copy"] == CopyRead(C, (), True)


async def test_exited_reattach_stays_on_a_thread_written_after_its_copy(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path, copy_age=7200.0)  # the copy is older than P
    session = _in(config, status=SessionStatus.EXITED)
    runtime = _restore_runtime(session)
    plugin = ClaudeTtyPlugin()
    started = _stubbed(plugin)

    await plugin.restore_session(runtime, session)

    assert runtime._command_for_backend.call_args.args[1][:2] == ["--resume", P]
    assert started[0]["start_at_end"] is True and started[0]["copy"] is None


async def test_exited_reattach_does_not_take_a_copy_another_session_runs_on(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    session = _in(config, status=SessionStatus.EXITED)
    other = _session(thread_id=C).model_copy(update={"id": "s2"})
    runtime = _restore_runtime(session, [other])
    plugin = ClaudeTtyPlugin()
    started = _stubbed(plugin)

    await plugin.restore_session(runtime, session)

    assert runtime._command_for_backend.call_args.args[1][:2] == ["--resume", P]
    assert started[0]["copy"] is None


async def test_a_control_swap_resumes_the_copy(tmp_path: Path) -> None:
    config = _config(tmp_path)
    session = _in(config)
    runtime = _restore_runtime(session)
    plugin = ClaudeTtyPlugin()
    started = _stubbed(plugin)

    await plugin.apply_model(runtime, session, model="opus")

    assert runtime._command_for_backend.call_args.args[1][:2] == ["--resume", C]
    stored = runtime.storage.update_session.call_args.kwargs["transport_state"]
    assert stored["thread_id"] == C
    (tailer,) = started
    assert tailer["thread_id"] == C and tailer["start_at_end"] is False
    assert tailer["copy"] == CopyRead(C, (), True)
    # Resolved after the old tailer was cancelled, so nothing followed under it.
    plugin._cancel_tailer.assert_awaited_once()  # type: ignore[attr-defined]


async def test_exited_reattach_stays_when_the_cli_cannot_find_the_copy(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    session = _in(config, status=SessionStatus.EXITED)
    runtime = _restore_runtime(session)
    plugin = ClaudeTtyPlugin()
    started = _stubbed(plugin)
    plugin._conversation_exists = AsyncMock(  # type: ignore[method-assign]
        side_effect=lambda thread, *args: thread == P
    )

    await plugin.restore_session(runtime, session)

    assert runtime._command_for_backend.call_args.args[1][:2] == ["--resume", P]
    assert started[0]["copy"] is None


async def test_boot_restore_does_not_take_a_copy_another_session_runs_on(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    _registry(config, C)
    session = _in(config)
    other = _session(thread_id=C).model_copy(update={"id": "s2"})
    runtime = _restore_runtime(session, [other])
    plugin = ClaudeTtyPlugin()
    started = _stubbed(plugin)

    await plugin.restore_session(runtime, session)

    assert started[0]["thread_id"] == P and started[0]["copy"] is None


async def test_boot_restore_of_a_remote_session_finds_its_copy_by_lineage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _session(launch_target_id="box")
    runtime = _restore_runtime(session)
    runtime._find_launch_target.return_value = SshLaunchTargetConfig(
        id="box", name="Box", ssh_destination="h"
    )
    monkeypatch.setattr(
        RemoteClaudeTranscriptByteSource,
        "find_copy_successors",
        lambda self, parent: [CopyCandidate(C, 5.0)] if parent == P else [],
    )
    plugin = ClaudeTtyPlugin()
    started = _stubbed(plugin)
    plugin._conversation_exists = AsyncMock(return_value=True)  # type: ignore[method-assign]

    await plugin.restore_session(runtime, session)

    assert started[0]["thread_id"] == C and started[0]["start_at_end"] is False
    assert started[0]["copy"] == CopyRead(C)
