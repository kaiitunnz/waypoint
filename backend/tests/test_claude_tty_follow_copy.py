"""claude_tty follows its claude process onto a copy of the thread, and re-points a
session whose conversation went on in a copy while Waypoint was not tailing."""

import asyncio
import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple
from unittest.mock import AsyncMock, MagicMock

import pytest

from claude_tty_transcripts import (
    FedSource,
    copy_records,
    derived,
    jsonl,
    prompt,
    write_jsonl,
)
from waypoint.backends.claude_code import thread_copies
from waypoint.backends.claude_code.thread_copies import (
    CopyRead,
    CopyWatch,
    copy_hops,
    newest_copy_hops,
    process_hops,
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

LINEAGE_C = ((P, "branch"), (P, "fork"))
LINEAGE_D = ((P, "branch"), (P, "fork"), (C, "branch"), (C, "fork"))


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


def _other(thread_id: str) -> SessionRecord:
    """Another session, running on ``thread_id``."""
    return _session(thread_id=thread_id).model_copy(update={"id": "s2"})


# ── pure helpers ─────────────────────────────────────────────────────────────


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


async def test_sibling_copies_pick_the_newest_and_owned_ones_are_skipped() -> None:
    tree = _Tree({P: [(D, 4), (C, 2)]})
    assert await newest_copy_hops(tree, P, _never) == [D]
    assert await newest_copy_hops(tree, P, lambda thread: thread == D) == [C]


# ── the tailer reads a copy's own records ────────────────────────────────────


def _runtime() -> MagicMock:
    runtime = MagicMock()
    runtime.storage.get_session.return_value = _session()
    runtime._emit_adapter_event = AsyncMock()
    runtime.update_session_fields = AsyncMock()
    runtime.publish_token_usage_record = AsyncMock()
    runtime._record_system_event = AsyncMock()
    return runtime


def _turn(text: str, *, tag: str | None = None) -> list[dict[str, Any]]:
    extra = {"forkedFrom": {"sessionId": tag}} if tag else {}
    return [
        prompt(text, **extra),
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
        jsonl(
            {
                "type": "system",
                "subtype": "compact_boundary",
                "compactMetadata": {"trigger": "manual"},
            },
            *_turn("old", tag=P),
            derived(C, (P, "branch")),
        )
    )
    await tailer._drain()
    assert runtime._emit_adapter_event.await_count == 0

    source.feed(jsonl(*_turn("new"), *_turn("stray", tag=P), *_turn("later")))
    await tailer._drain()

    assert _texts(runtime) == ["re new", "re later"]


async def test_a_copy_tailer_ignores_another_threads_lineage_record() -> None:
    runtime = _runtime()
    source = FedSource()
    tailer = TranscriptTailer("s1", source, runtime, MagicMock(), copy_thread=C)
    # A byte copy of another transcript carries that transcript's record.
    source.feed(jsonl(derived(OTHER, (P, "branch")), *_turn("old", tag=P)))

    await tailer._drain()

    assert _texts(runtime) == []


async def test_earlier_hops_are_replayed_before_the_tip() -> None:
    runtime = _runtime()
    hop, tip = FedSource(), FedSource()
    hop.feed(jsonl(*_turn("p", tag=P), derived(C, (P, "branch")), *_turn("in-c")))
    tip.feed(jsonl(*_turn("in-c", tag=C), derived(D, (C, "branch")), *_turn("in-d")))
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
    source.feed(jsonl(derived(C, (P, "branch")), *_turn("history")))
    await tailer._drain()
    assert _texts(runtime) == ["re history"]
    # The reply and the turn's end, neither setting a status.
    assert {c.args[4] for c in runtime._emit_adapter_event.call_args_list} == {None}
    assert not [
        c for c in runtime.update_session_fields.call_args_list if "status" in c.kwargs
    ]

    source.feed(jsonl(*_turn("live")))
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


async def test_a_stopped_copy_tailer_still_reads_the_whole_copy() -> None:
    runtime = _runtime()
    turns = [r for i in range(4) for r in _turn(f"t{i}")]
    data = jsonl(*_turn("old", tag=P), derived(C, (P, "branch")), *turns)
    tailer = TranscriptTailer(
        "s1", _ChunkedSource(data, 300), runtime, MagicMock(), copy_thread=C
    )
    assert tailer.catching_up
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


# ── the registry check ───────────────────────────────────────────────────────


def _source(live: str | None, lineage: ThreadLineage | None) -> MagicMock:
    source = MagicMock()
    source.live_thread_id.return_value = live
    source.thread_lineage.return_value = lineage
    return source


async def _process(
    source: MagicMock,
    watch: CopyWatch | None = None,
    owned: Callable[[str], bool] = _never,
) -> list[str]:
    return await process_hops(source, P, PID, "%0", watch or CopyWatch(), owned)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [100.0]
    monkeypatch.setattr(
        thread_copies, "time", SimpleNamespace(monotonic=lambda: now[0])
    )
    return now


@pytest.mark.parametrize("live", [None, P])
async def test_nothing_follows_while_the_process_is_on_its_thread(
    live: str | None,
) -> None:
    source = _source(live, None)

    assert await _process(source) == []

    source.thread_lineage.assert_not_called()


@pytest.mark.parametrize(
    ("live", "lineage", "hops"),
    [
        (C, ThreadLineage(True, LINEAGE_C), [C]),
        (D, ThreadLineage(True, LINEAGE_D), [C, D]),
        # The first prompt lay past the head the lookup read, so `copied` is unknown.
        (C, ThreadLineage(None, LINEAGE_C), [C]),
    ],
)
async def test_a_process_on_a_copy_is_followed_through_the_copies_before_it(
    live: str, lineage: ThreadLineage, hops: list[str]
) -> None:
    assert await _process(_source(live, lineage)) == hops


@pytest.mark.parametrize(
    "lineage",
    [
        ThreadLineage(True, ((P, "branch"), (P, "fork"), (C, "fork"))),
        # A /resume onto an ordinary thread: it has no lineage to wait for.
        ThreadLineage(False, None),
    ],
)
async def test_a_thread_that_is_not_a_followed_copy_is_asked_about_once(
    lineage: ThreadLineage,
) -> None:
    source = _source(D, lineage)
    watch = CopyWatch()

    for _ in range(3):
        assert await _process(source, watch) == []

    source.thread_lineage.assert_called_once_with(D)
    assert D in watch.rejected and not watch.retry


@pytest.mark.parametrize(("live", "lineage"), [(C, LINEAGE_C), (D, LINEAGE_D)])
async def test_a_copy_is_not_taken_through_a_thread_another_session_runs_on(
    live: str, lineage: tuple[tuple[str, str], ...]
) -> None:
    watch = CopyWatch()

    hops = await _process(
        _source(live, ThreadLineage(True, lineage)),
        watch,
        owned=lambda thread: thread == C,
    )

    assert hops == [] and live in watch.rejected


async def test_a_missing_lineage_is_asked_again_with_a_growing_wait(
    clock: list[float],
) -> None:
    source = _source(C, ThreadLineage(True, None))
    watch = CopyWatch()

    assert await _process(source, watch) == []
    clock[0] += 1
    assert await _process(source, watch) == []
    assert source.thread_lineage.call_count == 1  # inside the wait

    clock[0] += 2
    assert await _process(source, watch) == []
    assert source.thread_lineage.call_count == 2
    assert watch.retry[C].wait == 4.0  # the wait doubles

    source.thread_lineage.return_value = ThreadLineage(True, LINEAGE_C)
    clock[0] += 5
    assert await _process(source, watch) == [C]


async def test_a_lineage_that_never_arrives_is_given_up(clock: list[float]) -> None:
    source = _source(C, ThreadLineage(None, None))
    watch = CopyWatch()

    for _ in range(12):
        clock[0] += 100
        assert await _process(source, watch) == []
    asked = source.thread_lineage.call_count
    assert C in watch.rejected

    clock[0] += 100
    assert await _process(source, watch) == []
    assert source.thread_lineage.call_count == asked


# ── the tick moves the session ───────────────────────────────────────────────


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


def _run_old_tailer(plugin: ClaudeTtyPlugin) -> None:
    task = asyncio.create_task(asyncio.sleep(3600))
    plugin._tailers["s1"] = plugin_mod._TailerRun(MagicMock(), task)


async def _tick(plugin: ClaudeTtyPlugin, runtime: MagicMock, source: MagicMock) -> bool:
    return await plugin.follow_process_thread(
        runtime, runtime.storage.session, source, CopyWatch()
    )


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
    assert asked_source is source and isinstance(watch, CopyWatch)


async def test_the_tick_follows_a_process_that_moved_onto_a_copy(
    plugin: ClaudeTtyPlugin,
) -> None:
    runtime = _tick_runtime(_session())
    _run_old_tailer(plugin)
    source = _source(C, ThreadLineage(True, LINEAGE_C))

    assert await _tick(plugin, runtime, source) is True

    source.live_thread_id.assert_called_once_with(PID, "%0")
    state = runtime.storage.session.transport_state
    assert state["thread_id"] == C and state["pid"] == PID
    new: Any = plugin._tailers["s1"].tailer
    assert new.kwargs["copy_thread"] == C and not new.kwargs["replay_hops"]
    assert runtime.storage.session.context_usage is None
    runtime._record_system_event.assert_awaited_once()


async def test_the_tick_walks_a_chain_through_the_middle_copy(
    plugin: ClaudeTtyPlugin,
) -> None:
    runtime = _tick_runtime(_session())
    _run_old_tailer(plugin)
    source = _source(D, ThreadLineage(True, LINEAGE_D))

    assert await _tick(plugin, runtime, source)

    new: Any = plugin._tailers["s1"].tailer
    assert new.kwargs["copy_thread"] == D
    assert [hop for hop, _ in new.kwargs["replay_hops"]] == [C]
    # Each source reads its own thread's transcript.
    assert new.kwargs["replay_hops"][0][1]._path.name == f"{C}.jsonl"
    assert new.kwargs["source"]._path.name == f"{D}.jsonl"


async def test_the_tick_does_not_take_a_thread_another_session_runs_on(
    plugin: ClaudeTtyPlugin,
) -> None:
    runtime = _tick_runtime(_session(), [_other(C)])
    _run_old_tailer(plugin)
    source = _source(C, ThreadLineage(True, LINEAGE_C))

    assert not await _tick(plugin, runtime, source)

    runtime.update_session_fields.assert_not_called()


async def test_the_tick_yields_to_a_relaunch_during_its_lookup(
    plugin: ClaudeTtyPlugin,
) -> None:
    runtime = _tick_runtime(_session())
    _run_old_tailer(plugin)
    source = _source(C, ThreadLineage(True, LINEAGE_C))

    def relaunch(thread_id: str) -> ThreadLineage:
        runtime.storage.session = _session(thread_id=OTHER)
        return ThreadLineage(True, LINEAGE_C)

    source.thread_lineage.side_effect = relaunch

    assert not await _tick(plugin, runtime, source)

    runtime.update_session_fields.assert_not_called()


@pytest.mark.parametrize(("copy", "start_at_end"), [(CopyRead(C), False), (None, True)])
async def test_only_a_copy_is_read_from_its_start(
    plugin: ClaudeTtyPlugin, copy: CopyRead | None, start_at_end: bool
) -> None:
    runtime = _tick_runtime(_session())

    plugin._start_tailer(runtime, "s1", C, CWD, start_at_end=True, copy=copy)

    tailer: Any = plugin._tailers["s1"].tailer
    assert tailer.kwargs["start_at_end"] is start_at_end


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


def _config(tmp_path: Path, *, copy_age: float = 60.0) -> Path:
    """A config dir with thread P written an hour ago and its copy C after."""
    project = tmp_path / "projects" / encode_project_dir(CWD)
    now = time.time()
    write_jsonl(project / f"{P}.jsonl", [prompt("hi")], now - 3600)
    write_jsonl(project / f"{C}.jsonl", copy_records(C, P), now - copy_age)
    return tmp_path


def _registry(config: Path, thread: str, *, tmux: str) -> None:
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


def _recording_plugin(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[ClaudeTtyPlugin, list[dict[str, Any]], AsyncMock]:
    """A plugin that records the tailers it would start and the cancels it makes."""
    plugin = ClaudeTtyPlugin()
    started: list[dict[str, Any]] = []
    cancel = AsyncMock()

    def start(
        runtime: Any, session_id: str, thread_id: str, cwd: str, **kwargs: Any
    ) -> None:
        started.append({"thread_id": thread_id, **kwargs})

    monkeypatch.setattr(plugin, "_start_tailer", start)
    monkeypatch.setattr(plugin, "_spawn_rate_limit_watcher", MagicMock())
    monkeypatch.setattr(plugin, "_cancel_tailer", cancel)
    return plugin, started, cancel


class _Relaunch(NamedTuple):
    runtime: MagicMock
    started: list[dict[str, Any]]
    cancel: AsyncMock


async def _restore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    status: SessionStatus = SessionStatus.IDLE,
    registry: tuple[str, str] | None = None,
    others: list[SessionRecord] | None = None,
    copy_age: float = 60.0,
    swap: bool = False,
) -> _Relaunch:
    """Restore a session on thread P whose copy C is in the config dir, or apply a
    control change to it when ``swap``; ``registry`` is the (thread, tmux target)
    its process's registry entry holds."""
    config = _config(tmp_path, copy_age=copy_age)
    if registry:
        _registry(config, registry[0], tmux=registry[1])
    session = _session(status=status, launch_env={"CLAUDE_CONFIG_DIR": str(config)})
    runtime = _restore_runtime(session, others)
    plugin, started, cancel = _recording_plugin(monkeypatch)
    if swap:
        await plugin.apply_model(runtime, session, model="opus")
    else:
        await plugin.restore_session(runtime, session)
    return _Relaunch(runtime, started, cancel)


def _resumed(runtime: MagicMock) -> list[str]:
    return runtime._command_for_backend.call_args.args[1][:2]


async def test_boot_restore_follows_a_live_process_onto_its_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _restore(tmp_path, monkeypatch, registry=(C, "s1:@0.%0"))

    (tailer,) = run.started
    assert tailer["thread_id"] == C and tailer["copy"] == CopyRead(C)
    written = run.runtime.update_session_fields.await_args.kwargs
    assert written["transport_state"]["thread_id"] == C
    assert written["transport_state"]["pid"] == PID


@pytest.mark.parametrize(
    ("registry", "owned"),
    [
        # Another copy exists, but the registry says this pane still writes P.
        ((P, "s1:@0.%0"), False),
        ((C, "other:@3.%7"), False),
        ((C, "s1:@0.%0"), True),
    ],
    ids=["own thread", "another pane's entry", "a copy another session runs on"],
)
async def test_boot_restore_stays_on_its_thread(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    registry: tuple[str, str],
    owned: bool,
) -> None:
    run = await _restore(
        tmp_path, monkeypatch, registry=registry, others=[_other(C)] if owned else None
    )

    (tailer,) = run.started
    assert tailer["thread_id"] == P and tailer["copy"] is None
    assert tailer["start_at_end"] is True
    run.runtime.update_session_fields.assert_not_called()


@pytest.mark.parametrize("swap", [False, True], ids=["exited reattach", "control swap"])
async def test_a_relaunch_resumes_the_copy_and_reads_its_own_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, swap: bool
) -> None:
    run = await _restore(
        tmp_path,
        monkeypatch,
        status=SessionStatus.IDLE if swap else SessionStatus.EXITED,
        swap=swap,
    )

    assert _resumed(run.runtime) == ["--resume", C]
    stored = run.runtime.storage.update_session.call_args.kwargs["transport_state"]
    assert stored["thread_id"] == C
    (tailer,) = run.started
    assert tailer["thread_id"] == C and tailer["copy"] == CopyRead(C, (), True)
    # A control swap resolves the copy after the old tailer was cancelled, so
    # nothing followed under it.
    assert run.cancel.await_count == int(swap)


async def test_exited_reattach_stays_on_a_thread_written_after_its_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _restore(
        tmp_path, monkeypatch, status=SessionStatus.EXITED, copy_age=7200.0
    )

    assert _resumed(run.runtime) == ["--resume", P]
    assert run.started[0]["start_at_end"] is True and run.started[0]["copy"] is None


async def test_exited_reattach_does_not_take_a_copy_another_session_runs_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _restore(
        tmp_path, monkeypatch, status=SessionStatus.EXITED, others=[_other(C)]
    )

    assert _resumed(run.runtime) == ["--resume", P]
    assert run.started[0]["copy"] is None


async def test_exited_reattach_stays_when_the_cli_cannot_find_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        ClaudeTtyPlugin,
        "_conversation_exists",
        AsyncMock(side_effect=lambda thread, *args: thread == P),
    )

    run = await _restore(tmp_path, monkeypatch, status=SessionStatus.EXITED)

    assert _resumed(run.runtime) == ["--resume", P]
    assert run.started[0]["copy"] is None


@pytest.mark.parametrize("swap", [False, True], ids=["exited reattach", "control swap"])
async def test_a_copy_that_vanishes_before_the_resume_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, swap: bool
) -> None:
    # The CLI finds the copy while the lookup runs and not when the launch checks.
    monkeypatch.setattr(
        ClaudeTtyPlugin,
        "_conversation_exists",
        AsyncMock(side_effect=[True, False]),
    )

    run = await _restore(
        tmp_path,
        monkeypatch,
        status=SessionStatus.IDLE if swap else SessionStatus.EXITED,
        swap=swap,
    )

    assert _resumed(run.runtime)[0] == "--session-id"
    assert run.started[0]["copy"] is None and run.started[0]["start_at_end"] is False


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
    monkeypatch.setattr(
        ClaudeTtyPlugin, "_conversation_exists", AsyncMock(return_value=True)
    )
    plugin, started, _ = _recording_plugin(monkeypatch)

    await plugin.restore_session(runtime, session)

    assert started[0]["thread_id"] == C and started[0]["copy"] == CopyRead(C)
