"""claude_tty follows its claude process onto a copy of the thread, and re-points a
session whose conversation went on in a copy while Waypoint was not tailing."""

import asyncio
import inspect
import json
import logging
import threading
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
from waypoint.backends import transcript_fs_remote_script as script
from waypoint.backends.claude_code import thread_copies
from waypoint.backends.claude_code.thread_copies import (
    CopyCandidate,
    CopyRead,
    CopyWatch,
    Hop,
    LiveCopySource,
    OwnedThreads,
    ThreadLineage,
    copy_hops,
    newest_copy_hops,
    process_hops,
)
from waypoint.backends.claude_code.threads import encode_project_dir
from waypoint.backends.claude_tty import plugin as plugin_mod
from waypoint.backends.claude_tty import tailer as tailer_mod
from waypoint.backends.claude_tty.byte_source import (
    READ_LIMIT,
    LocalTranscriptByteSource,
    RemoteClaudeTranscriptByteSource,
    TranscriptRead,
)
from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin
from waypoint.backends.claude_tty.tailer import TranscriptTailer
from waypoint.backends.transcripts import TranscriptUnavailableError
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
# The edge the CLI adds from a copy to itself when it compacts.
COMPACT_C = ((C, "compact"),)
COMPACT_D = ((D, "compact"),)
# D copied C after C compacted, then D compacted.
COMPACT_MIDDLE = (
    (P, "branch"),
    (P, "fork"),
    (C, "compact"),
    (C, "branch"),
    (D, "compact"),
)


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
    assert copy_hops(LINEAGE_C, P, C) == [Hop(C)]
    assert copy_hops(LINEAGE_D, P, D) == [Hop(C), Hop(D)]
    assert copy_hops(LINEAGE_D, C, D) == [Hop(D)]


def test_only_the_tip_of_the_hops_carries_the_boundary() -> None:
    assert copy_hops(LINEAGE_C, P, C, 40) == [Hop(C, 40)]
    assert copy_hops(LINEAGE_D, P, D, 40) == [Hop(C), Hop(D, 40)]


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
    assert copy_hops(through_clear, C, D) == [Hop(D)]


def test_hops_ignore_the_edge_a_compacted_tip_has_to_itself() -> None:
    assert copy_hops(LINEAGE_C + COMPACT_C, P, C) == [Hop(C)]
    assert copy_hops(LINEAGE_D + COMPACT_D, P, D) == [Hop(C), Hop(D)]
    assert copy_hops(COMPACT_MIDDLE, P, D) == [Hop(C), Hop(D)]
    assert copy_hops(COMPACT_C, P, C) == []


class _Tree:
    """The copies each thread has, each written after its parent."""

    def __init__(self, tree: dict[str, list[tuple[Any, ...]]]) -> None:
        self.tree = tree

    def find_copy_successors(self, parent: str) -> list[CopyCandidate]:
        return [CopyCandidate(*candidate) for candidate in self.tree.get(parent, [])]


def _never(_: str) -> bool:
    return False


async def test_the_newest_written_member_wins_through_a_chain() -> None:
    tree = _Tree({P: [(C, 2)], C: [(D, 3)]})
    assert await newest_copy_hops(tree, P, _never) == [Hop(C), Hop(D)]


async def test_each_hop_of_a_walk_carries_the_boundary_its_candidate_had() -> None:
    tree = _Tree({P: [(C, 2, 11)], C: [(D, 3, 22)]})

    assert await newest_copy_hops(tree, P, _never) == [Hop(C, 11), Hop(D, 22)]


def test_a_copy_to_read_takes_the_boundary_of_the_hop_it_ends_with() -> None:
    hops = [Hop(C), Hop(D, 22)]

    assert CopyRead.through(hops, quiet_history=True) == CopyRead(
        D, (Hop(C),), True, 22
    )
    assert CopyRead.through([]) is None


async def test_sibling_copies_pick_the_newest_and_owned_ones_are_skipped() -> None:
    tree = _Tree({P: [(D, 4), (C, 2)]})
    assert await newest_copy_hops(tree, P, _never) == [Hop(D)]
    assert await newest_copy_hops(tree, P, lambda thread: thread == D) == [Hop(C)]


# ── the tailer reads a copy's own records ────────────────────────────────────


def _runtime() -> MagicMock:
    runtime = MagicMock()
    runtime.storage.get_session.return_value = _session()
    runtime._emit_adapter_event = AsyncMock()
    runtime.update_session_fields = AsyncMock()
    runtime.publish_token_usage_record = AsyncMock()
    runtime._record_system_event = AsyncMock()
    return runtime


def _turn(text: str, *, tag: str | None = None, pad: int = 0) -> list[dict[str, Any]]:
    extra = {"forkedFrom": {"sessionId": tag}} if tag else {}
    return [
        prompt(text, **extra),
        {
            "pad": "x" * pad,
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


class _FileSource(FedSource):
    """A transcript file read by offset, a ``chunk`` of bytes at a time, with the
    boundary where a copy's own records start."""

    def __init__(self, chunk: int = 1 << 30) -> None:
        super().__init__()
        self._data = b""
        self._chunk = chunk
        self._boundary: int | None = None

    @property
    def size(self) -> int:
        return len(self._data)

    def append(self, *records: dict[str, Any]) -> None:
        self._data += jsonl(*records)

    def append_raw(self, data: bytes) -> None:
        self._data += data

    def mark_boundary(self) -> None:
        """The records appended from now on are the copy's own."""
        self._boundary = len(self._data)

    def copy_boundary(self) -> int | None:
        return self._boundary

    def read_from(
        self, offset: int, *, metadata_only: bool = False, force: bool = False
    ) -> TranscriptRead:
        data = b"" if metadata_only else self._data[offset : offset + self._chunk]
        return TranscriptRead(
            observed=True, data=data, size=len(self._data), identity=(1, 1)
        )


def _copy_tailer(
    source: _FileSource | LocalTranscriptByteSource, runtime: MagicMock, **kwargs: Any
) -> TranscriptTailer:
    return TranscriptTailer(
        "s1", source, runtime, MagicMock(), copy_boundary=source.copy_boundary, **kwargs
    )


def _copy_of_p(source: _FileSource, *own: dict[str, Any]) -> _FileSource:
    """``source`` holding what a copy of P copies, its lineage, then ``own``."""
    source.append(
        {"type": "system", "subtype": "compact_boundary"},
        *_turn("untagged"),
        *_turn("old", tag=P),
        derived(C, (P, "branch")),
    )
    source.mark_boundary()
    source.append(*own)
    return source


async def test_a_copy_tailer_starts_at_its_boundary(
    caplog: pytest.LogCaptureFixture,
) -> None:
    runtime = _runtime()
    source = _FileSource()
    # A line that is not JSON sits in the copied records: it is never read.
    source.append_raw(b"not json\n")
    _copy_of_p(source, *_turn("new"), *_turn("stray", tag=P), *_turn("later"))
    tailer = _copy_tailer(source, runtime)
    assert tailer.catching_up

    with caplog.at_level(logging.WARNING):
        await tailer._catch_up()

    assert _texts(runtime) == ["re new", "re later"]
    assert "decode error" not in caplog.text
    assert not tailer.catching_up


async def test_a_copy_tailer_over_a_file_on_disk_reads_from_its_boundary(
    tmp_path: Path,
) -> None:
    runtime = _runtime()
    project = tmp_path / "projects" / encode_project_dir(CWD)
    write_jsonl(
        project / f"{C}.jsonl",
        [
            *_turn("untagged"),
            *_turn("old", tag=P),
            derived(C, (P, "branch")),
            *_turn("new"),
        ],
    )
    source = LocalTranscriptByteSource(CWD, C, str(tmp_path))
    tailer = TranscriptTailer(
        "s1", source, runtime, MagicMock(), copy_boundary=source.copy_boundary
    )

    await tailer._catch_up()

    assert _texts(runtime) == ["re new"]


async def test_a_copy_tailer_waits_for_its_boundary_and_asks_again_as_the_file_grows() -> (
    None
):
    runtime = _runtime()
    source = _FileSource()
    source.append(*_turn("old", tag=P))
    boundary = MagicMock(return_value=None)
    tailer = TranscriptTailer(
        "s1", source, runtime, MagicMock(), copy_boundary=boundary
    )

    await tailer._drain()
    await tailer._drain()
    assert boundary.call_count == 1  # the file has not grown since it was asked
    assert tailer.catching_up and _texts(runtime) == []

    source.append(*_turn("more", tag=P))
    await tailer._drain()
    await tailer._drain()
    assert boundary.call_count == 2

    source.append(derived(C, (P, "branch")))
    boundary.return_value = source.size
    source.append(*_turn("new"))
    await tailer._catch_up()

    assert boundary.call_count == 3
    assert _texts(runtime) == ["re new"]
    assert not tailer.catching_up


async def test_a_boundary_written_after_the_size_was_read_is_asked_for_again() -> None:
    runtime = _runtime()
    source = _FileSource()
    source.append(*_turn("old", tag=P))
    found: list[int] = []

    def boundary() -> int | None:
        # The copy's lineage lands between the tailer's size read and the search.
        if not found:
            source.append(derived(C, (P, "branch")))
            found.append(source.size)
            source.append(*_turn("new"))
        return found[0]

    tailer = TranscriptTailer(
        "s1", source, runtime, MagicMock(), copy_boundary=boundary
    )

    await tailer._drain()
    await tailer._catch_up()

    assert _texts(runtime) == ["re new"]
    runtime._record_system_event.assert_not_awaited()


async def test_earlier_hops_are_replayed_from_their_boundaries_before_the_tip() -> None:
    runtime = _runtime()
    hop, tip = _FileSource(), _FileSource()
    hop.append(*_turn("before-c"), derived(C, (P, "branch")))
    hop.mark_boundary()
    hop.append(*_turn("in-c"))
    tip.append(*_turn("in-c", tag=C), derived(D, (C, "branch")))
    tip.mark_boundary()
    tip.append(*_turn("in-d"))
    tailer = _copy_tailer(tip, runtime, replay_hops=[(hop, hop.copy_boundary)])
    tailer.stop()

    await tailer.run()

    assert _texts(runtime) == ["re in-c", "re in-d"]
    assert not tailer.catching_up
    calls = [(c.args[2], c.args[4]) for c in runtime._emit_adapter_event.call_args_list]
    tip_at = [text for text, _ in calls].index("re in-d")
    # The copy passed through sets no status, the one reached does.
    assert all(status is None for _, status in calls[:tip_at])
    assert any(status is not None for _, status in calls[tip_at:])


def _trace(runtime: MagicMock) -> list[tuple[str, Any]]:
    """The events emitted and the statuses updated, in order, as (what, status)."""
    trace: list[tuple[str, Any]] = []

    async def emit(
        session_id: str, kind: Any, text: str, metadata: Any, status: Any
    ) -> None:
        trace.append((text, status))

    async def update(session_id: str, **fields: Any) -> None:
        if "status" in fields:
            trace.append(("status update", fields["status"]))

    runtime._emit_adapter_event = AsyncMock(side_effect=emit)
    runtime.update_session_fields = AsyncMock(side_effect=update)
    return trace


async def test_quiet_history_sets_no_status_until_new_records() -> None:
    runtime = _runtime()
    source = _FileSource()
    _copy_of_p(source, *_turn("history"))
    tailer = _copy_tailer(source, runtime, quiet_history=True)
    await tailer._catch_up()
    assert _texts(runtime) == ["re history"]
    # The reply and the turn's end, neither setting a status.
    assert {c.args[4] for c in runtime._emit_adapter_event.call_args_list} == {None}
    assert not [
        c for c in runtime.update_session_fields.call_args_list if "status" in c.kwargs
    ]

    source.append(*_turn("live"))
    await tailer._drain()

    statuses = [c.args[4] for c in runtime._emit_adapter_event.call_args_list]
    assert any(status is not None for status in statuses)


async def test_a_chunk_that_straddles_the_end_of_the_history_is_quiet_only_up_to_it() -> (
    None
):
    runtime = _runtime()
    trace = _trace(runtime)
    source = _FileSource()
    _copy_of_p(source, *_turn("history"))
    tailer = _copy_tailer(source, runtime, quiet_history=True)
    await tailer._drain()  # notes where the history ends
    source.append(*_turn("live"))

    await tailer._drain()  # one read holds the history and the live turn

    assert [
        (text, status is None) for text, status in trace if text.startswith("re")
    ] == [
        ("re history", True),
        ("re live", False),
    ]
    # The turn's end after each reply follows its status.
    assert [status is None for _, status in trace] == [True, True, False, False]


def _queued(text: str) -> dict[str, Any]:
    """A human prompt the CLI queued while a turn ran."""
    return prompt(text, origin={"kind": "human"}, promptSource="queued")


async def test_a_queued_prompt_in_the_history_sets_no_status() -> None:
    runtime = _runtime()
    trace = _trace(runtime)
    source = _FileSource()
    _copy_of_p(source, *_turn("history"), _queued("queued in the history"))
    tailer = _copy_tailer(source, runtime, quiet_history=True)
    await tailer._drain()  # notes where the history ends
    source.append(_queued("queued after it"))

    await tailer._drain()

    updates = [status for what, status in trace if what == "status update"]
    assert updates == [SessionStatus.RUNNING]


async def test_quiet_records_do_not_observe_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime()
    source = _FileSource()
    _copy_of_p(source, *_turn("history"))
    tailer = _copy_tailer(source, runtime, quiet_history=True)
    observe = AsyncMock()
    monkeypatch.setattr(tailer, "_maybe_observe_model", observe)
    await tailer._drain()
    source.append(*_turn("live"))

    await tailer._drain()

    assert [c.args[0]["message"]["id"] for c in observe.await_args_list] == ["m-live"]


async def test_a_failing_earlier_copy_does_not_stop_the_ones_after_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    runtime = _runtime()
    broken = MagicMock()
    broken.read_from.side_effect = OSError("the copy is gone")
    hop, tip = _FileSource(), _FileSource()
    hop.append(*_turn("before-d"), derived(D, (C, "branch")))
    hop.mark_boundary()
    hop.append(*_turn("in-d"))
    tip.append(derived(OTHER, (D, "branch")))
    tip.mark_boundary()
    tip.append(*_turn("in-tip"))
    tailer = _copy_tailer(
        tip,
        runtime,
        replay_hops=[(broken, lambda: 0), (hop, hop.copy_boundary)],
    )
    tailer.stop()

    with caplog.at_level(logging.WARNING):
        await tailer.run()

    assert _texts(runtime) == ["re in-d", "re in-tip"]
    assert "replaying an earlier copy failed" in caplog.text
    assert "crashed" not in caplog.text


async def test_an_earlier_copy_that_could_not_be_read_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    runtime = _runtime()
    hop, tip = _FileSource(), _FileSource()
    hop.append(*_turn("before-d"), derived(D, (C, "branch")))
    hop.mark_boundary()
    hop.append(*_turn("in-d"))
    tip.append(derived(OTHER, (D, "branch")))
    tip.mark_boundary()
    tip.append(*_turn("in-tip"))

    def unreachable() -> int | None:
        raise TranscriptUnavailableError("the host could not be reached")

    tailer = _copy_tailer(tip, runtime, replay_hops=[(hop, unreachable)])
    tailer.stop()

    with caplog.at_level(logging.WARNING):
        await tailer.run()

    assert _texts(runtime) == ["re in-tip"]
    assert "an earlier copy was not read to its end" in caplog.text


async def test_a_boundary_the_host_could_not_give_is_asked_for_again_after_a_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [100.0]
    monkeypatch.setattr(tailer_mod, "time", SimpleNamespace(monotonic=lambda: now[0]))
    runtime = _runtime()
    source = _copy_of_p(_FileSource(), *_turn("new"))
    asked: list[int] = []

    def boundary() -> int | None:
        asked.append(len(asked))
        if len(asked) == 1:
            raise TranscriptUnavailableError("the host could not be reached")
        return source.copy_boundary()

    tailer = TranscriptTailer(
        "s1", source, runtime, MagicMock(), copy_boundary=boundary
    )

    await tailer._drain()
    assert len(asked) == 1 and _texts(runtime) == []

    # The file has not grown, and the wait is not over.
    now[0] += tailer_mod._BOUNDARY_RETRY_SECONDS - 1
    await tailer._drain()
    assert len(asked) == 1

    now[0] += 2
    await tailer._catch_up()
    assert len(asked) == 2
    assert _texts(runtime) == ["re new"]


async def test_a_drain_says_whether_it_read_a_full_chunk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tailer_mod, "READ_LIMIT", 300)
    source = _FileSource(chunk=300)
    source.append(*_turn("a"), *_turn("b"))
    tailer = TranscriptTailer("s1", source, _runtime(), MagicMock())

    reads = [await tailer._drain() for _ in range(source.size // 300 + 2)]

    assert reads == [True] * (source.size // 300) + [False, False]


async def test_the_loop_reads_on_at_once_after_a_full_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tailer_mod, "READ_LIMIT", 300)
    runtime = _runtime()
    source = _FileSource(chunk=300)
    source.append(*[record for i in range(6) for record in _turn(f"t{i}")])
    tailer = TranscriptTailer("s1", source, runtime, MagicMock())
    sleeps: list[float] = []
    real_sleep = asyncio.sleep

    async def sleep(delay: float) -> None:
        sleeps.append(delay)
        if delay == tailer_mod._POLL_INTERVAL:
            tailer.stop()
        await real_sleep(0)

    monkeypatch.setattr(tailer_mod.asyncio, "sleep", sleep)

    await asyncio.wait_for(tailer.run(), 5)

    # The poll interval is waited out once the backlog is read, not between reads.
    full = source.size // 300
    assert sleeps[: full + 1] == [0] * full + [tailer_mod._POLL_INTERVAL]
    assert _texts(runtime) == [f"re t{i}" for i in range(6)]


async def test_a_copy_of_several_reads_is_emitted_once_each_and_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _runtime()
    own = [record for i in range(12) for record in _turn(f"t{i}", pad=90_000)]
    prefix = [*_turn("old", tag=P), derived(C, (P, "branch"))]
    project = tmp_path / "projects" / encode_project_dir(CWD)
    write_jsonl(project / f"{C}.jsonl", [*prefix, *own])
    ends = [len(jsonl(*prefix, *own[: n + 1])) for n in range(len(own))]
    # Some record starts in one read and ends in the next.
    assert any(
        start // READ_LIMIT != (end - 1) // READ_LIMIT
        for start, end in zip(ends, ends[1:], strict=False)
    )
    source = LocalTranscriptByteSource(CWD, C, str(tmp_path))
    read_from = source.read_from
    sizes: list[int] = []

    def counting(offset: int, **kwargs: Any) -> TranscriptRead:
        read = read_from(offset, **kwargs)
        sizes.append(len(read.data))
        return read

    monkeypatch.setattr(source, "read_from", counting)
    tailer = _copy_tailer(source, runtime)

    await tailer._catch_up()

    assert _texts(runtime) == [f"re t{i}" for i in range(12)]
    assert max(sizes) <= READ_LIMIT and len(sizes) > 4


async def test_a_stopped_copy_tailer_still_reads_the_whole_copy() -> None:
    runtime = _runtime()
    source = _FileSource(chunk=300)
    _copy_of_p(source, *[r for i in range(4) for r in _turn(f"t{i}")])
    tailer = _copy_tailer(source, runtime)
    assert tailer.catching_up
    tailer.stop()

    await tailer.run()

    assert _texts(runtime) == [f"re t{i}" for i in range(4)]
    assert not tailer.catching_up


async def test_a_stopped_tailer_reads_a_backlog_of_several_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tailer_mod, "READ_LIMIT", 300)
    runtime = _runtime()
    source = _FileSource(chunk=300)
    source.append(*[r for i in range(6) for r in _turn(f"t{i}")])
    assert source.size > 3 * 300
    tailer = TranscriptTailer("s1", source, runtime, MagicMock())
    tailer.stop()

    await tailer.run()

    assert _texts(runtime) == [f"re t{i}" for i in range(6)]


async def test_a_tailer_on_a_missing_copy_stops_without_waiting_for_it() -> None:
    missing = MagicMock()
    missing.read_from.return_value = TranscriptRead(observed=False)
    unwritten = _FileSource()  # a file whose own lineage is not written yet
    unwritten.append(*_turn("old", tag=P))
    tailers = [
        TranscriptTailer(
            "s1", missing, _runtime(), MagicMock(), copy_boundary=MagicMock()
        ),
        _copy_tailer(unwritten, _runtime()),
    ]

    for tailer in tailers:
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
) -> list[Hop]:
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
        (C, ThreadLineage(True, LINEAGE_C, 7), [Hop(C, 7)]),
        (D, ThreadLineage(True, LINEAGE_D, 7), [Hop(C), Hop(D, 7)]),
        # The first prompt lay past the head the lookup read, so `copied` is unknown.
        (C, ThreadLineage(None, LINEAGE_C), [Hop(C)]),
        # The CLI adds an edge from a copy to itself when it compacts.
        (C, ThreadLineage(True, LINEAGE_C + COMPACT_C), [Hop(C)]),
        (D, ThreadLineage(True, LINEAGE_D + COMPACT_D), [Hop(C), Hop(D)]),
        (D, ThreadLineage(True, COMPACT_MIDDLE), [Hop(C), Hop(D)]),
    ],
    ids=[
        "a copy",
        "a copy of a copy",
        "a head that shows nothing",
        "a copy that compacted",
        "a copy of a copy that compacted",
        "a middle copy that compacted",
    ],
)
async def test_a_process_on_a_copy_is_followed_through_the_copies_before_it(
    live: str, lineage: ThreadLineage, hops: list[Hop]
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
    assert await _process(source, watch) == [Hop(C)]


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
    """Takes the arguments a ``TranscriptTailer`` does, and no others."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        bound = inspect.signature(TranscriptTailer).bind(*args, **kwargs)
        self.kwargs = dict(bound.arguments)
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

    def next_sequence(self, session_id: str) -> int:
        return 1

    def set_conversation_from(self, session_id: str, sequence: int) -> None:
        pass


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


def test_only_the_local_source_is_asked_where_its_process_is(tmp_path: Path) -> None:
    local = LocalTranscriptByteSource(CWD, P, str(tmp_path))
    remote = RemoteClaudeTranscriptByteSource(
        MagicMock(),
        "s1",
        P,
        SshLaunchTargetConfig(id="r", name="R", ssh_destination="h"),
        None,
    )

    assert isinstance(local, LiveCopySource)
    assert not isinstance(remote, LiveCopySource)
    assert not isinstance(FedSource(), LiveCopySource)


@pytest.mark.parametrize("fails", [False, True], ids=["checks", "a check fails"])
async def test_the_tailer_loop_asks_the_plugin_where_its_process_is(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    fails: bool,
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
        if fails and len(calls) == 1:
            raise OSError("the registry is gone")
        if len(calls) < 3:
            return False
        tailer.stop()  # what a swap does to the tailer that asked
        return True

    plugin.follow_process_thread = follow

    with caplog.at_level(logging.WARNING):
        await asyncio.wait_for(tailer.run(), 5)

    # A failed check is logged, and the next one still happens.
    assert len(calls) == 3
    assert ("process thread check failed" in caplog.text) is fails
    asked_runtime, session, asked_source, watch = calls[0]
    assert asked_runtime is runtime and session.id == "s1"
    assert asked_source is source and isinstance(watch, CopyWatch)


async def test_a_source_that_cannot_name_its_process_thread_is_never_ticked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tailer_mod, "_POLL_INTERVAL", 0.001)
    monkeypatch.setattr(tailer_mod, "_REGISTRY_CHECK_INTERVAL", 0.002)
    plugin = MagicMock()
    plugin.follow_process_thread = AsyncMock(return_value=False)
    tailer = TranscriptTailer("s1", FedSource(), _runtime(), plugin)
    task = asyncio.create_task(tailer.run())
    await asyncio.sleep(0.05)
    tailer.stop()

    await asyncio.wait_for(task, 5)

    plugin.follow_process_thread.assert_not_called()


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
    assert new.kwargs["copy_boundary"] == new.kwargs["source"].copy_boundary
    assert not new.kwargs["replay_hops"]
    assert new.kwargs["quiet_history"] is False
    # The copy carries the conversation and its context.
    assert "context_usage" not in runtime.update_session_fields.await_args.kwargs
    runtime._record_system_event.assert_awaited_once()


async def test_a_clear_still_clears_the_context_usage(
    plugin: ClaudeTtyPlugin, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _tick_runtime(_session())
    _run_old_tailer(plugin)
    monkeypatch.setattr(
        LocalTranscriptByteSource, "find_clear_successor", lambda self, *args: OTHER
    )

    assert await plugin.follow_clear(runtime, "s1")

    written = runtime.update_session_fields.await_args.kwargs
    assert written["transport_state"]["thread_id"] == OTHER
    assert written["context_usage"] is None
    runtime._record_system_event.assert_not_called()


async def test_the_tick_walks_a_chain_through_the_middle_copy(
    plugin: ClaudeTtyPlugin,
) -> None:
    runtime = _tick_runtime(_session())
    _run_old_tailer(plugin)
    source = _source(D, ThreadLineage(True, LINEAGE_D))

    assert await _tick(plugin, runtime, source)

    new: Any = plugin._tailers["s1"].tailer
    ((hop_source, hop_boundary),) = new.kwargs["replay_hops"]
    # Each source reads its own thread's transcript, from its own boundary.
    assert hop_source._path.name == f"{C}.jsonl"
    assert hop_boundary == hop_source.copy_boundary
    assert new.kwargs["source"]._path.name == f"{D}.jsonl"
    assert new.kwargs["copy_boundary"] == new.kwargs["source"].copy_boundary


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
    assert (tailer.kwargs["copy_boundary"] is None) is (copy is None)


async def test_a_boundary_a_lookup_saw_is_not_searched_for_again(
    plugin: ClaudeTtyPlugin, monkeypatch: pytest.MonkeyPatch
) -> None:
    def searched(self: LocalTranscriptByteSource) -> int | None:
        raise AssertionError("searched for a boundary a lookup had seen")

    monkeypatch.setattr(LocalTranscriptByteSource, "copy_boundary", searched)
    runtime = _tick_runtime(_session())

    plugin._start_tailer(
        runtime,
        "s1",
        D,
        CWD,
        copy=CopyRead(D, (Hop(C), Hop(OTHER, 5)), False, 42),
    )

    tailer: Any = plugin._tailers["s1"].tailer
    assert tailer.kwargs["copy_boundary"]() == 42
    (searching, searching_boundary), (known, known_boundary) = tailer.kwargs[
        "replay_hops"
    ]
    # An earlier copy a lookup saw nothing of is searched for, as the tip would be.
    assert searching_boundary == searching.copy_boundary
    assert known_boundary() == 5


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


async def test_a_tailer_that_does_not_finish_in_the_grace_is_cancelled(
    plugin: ClaudeTtyPlugin, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(plugin_mod, "_CANCEL_GRACE_SECONDS", 0.05)
    tailer = MagicMock()
    tailer.catching_up = True
    task = asyncio.create_task(asyncio.sleep(3600))
    plugin._tailers["s1"] = plugin_mod._TailerRun(tailer, task)

    await asyncio.wait_for(plugin._cancel_tailer("s1"), 2)

    tailer.stop.assert_called_once_with()
    assert task.cancelled()


async def test_a_settled_tailer_is_cancelled_at_once(plugin: ClaudeTtyPlugin) -> None:
    tailer = MagicMock()
    tailer.catching_up = False
    task = asyncio.create_task(asyncio.sleep(3600))
    plugin._tailers["s1"] = plugin_mod._TailerRun(tailer, task)

    await plugin._cancel_tailer("s1")

    tailer.stop.assert_not_called()
    assert task.cancelled()


# ── restore and relaunch resolve the copy ────────────────────────────────────

TMUX = "s1:@0.%0"


def _config(tmp_path: Path, *, copy_age: float = 60.0, compacted: bool = False) -> Path:
    """A config dir with thread P written an hour ago and its copy C after, which
    has compacted when ``compacted``."""
    project = tmp_path / "projects" / encode_project_dir(CWD)
    now = time.time()
    write_jsonl(project / f"{P}.jsonl", [prompt("hi")], now - 3600)
    write_jsonl(
        project / f"{C}.jsonl",
        [
            *copy_records(C, P),
            *([derived(C, *LINEAGE_C, *COMPACT_C)] if compacted else []),
        ],
        now - copy_age,
    )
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
    """A plugin that records the tailers it starts, which are fakes, and the cancels
    it makes."""
    plugin = ClaudeTtyPlugin()
    started: list[dict[str, Any]] = []
    cancel = AsyncMock()
    start_tailer = plugin._start_tailer

    def start(
        runtime: Any, session_id: str, thread_id: str, cwd: str, **kwargs: Any
    ) -> None:
        started.append({"thread_id": thread_id, **kwargs})
        start_tailer(runtime, session_id, thread_id, cwd, **kwargs)

    monkeypatch.setattr(plugin_mod, "TranscriptTailer", _FakeTailer)
    monkeypatch.setattr(plugin, "_start_tailer", start)
    monkeypatch.setattr(plugin, "_spawn_rate_limit_watcher", MagicMock())
    monkeypatch.setattr(plugin, "_cancel_tailer", cancel)
    return plugin, started, cancel


def _cli_finds(monkeypatch: pytest.MonkeyPatch, *threads: str) -> AsyncMock:
    """Lets the CLI resume only ``threads``; the mock records what it was asked."""
    exists = AsyncMock(side_effect=lambda thread, *args: thread in threads)
    monkeypatch.setattr(ClaudeTtyPlugin, "_conversation_exists", exists)
    return exists


def _asked(exists: AsyncMock) -> list[str]:
    return [call.args[0] for call in exists.await_args_list]


REMOTE_BOUNDARY = 77


def _remote_copy_of_p(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        RemoteClaudeTranscriptByteSource,
        "find_copy_successors",
        lambda self, parent: (
            [CopyCandidate(C, 5.0, REMOTE_BOUNDARY)] if parent == P else []
        ),
    )


class _Relaunch(NamedTuple):
    runtime: MagicMock
    started: list[dict[str, Any]]
    cancel: AsyncMock
    plugin: ClaudeTtyPlugin
    # Where C's own records start, as the lookups that find it see.
    boundary: int | None

    @property
    def tailer(self) -> dict[str, Any]:
        """What the plugin built the tailer with."""
        tailer: Any = self.plugin._tailers["s1"].tailer
        return tailer.kwargs


async def _restore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    status: SessionStatus = SessionStatus.IDLE,
    registry: tuple[str, str] | None = None,
    others: list[SessionRecord] | None = None,
    copy_age: float = 60.0,
    compacted: bool = False,
    swap: bool = False,
    remote: bool = False,
    on_kill: Callable[[MagicMock, SessionRecord], None] | None = None,
) -> _Relaunch:
    """Restore a session on thread P whose copy C is in the config dir, or apply a
    control change to it when ``swap``. ``registry`` is the (thread, tmux target)
    its process's registry entry holds, and ``on_kill`` runs as its pane is
    killed."""
    config = _config(tmp_path, copy_age=copy_age, compacted=compacted)
    if registry:
        _registry(config, registry[0], tmux=registry[1])
    session = _session(
        status=status,
        launch_env={"CLAUDE_CONFIG_DIR": str(config)},
        launch_target_id="box" if remote else None,
    )
    runtime = _restore_runtime(session, others)
    if remote:
        runtime._find_launch_target.return_value = SshLaunchTargetConfig(
            id="box", name="Box", ssh_destination="h"
        )
    if on_kill is not None:
        runtime.tmux.kill_session = AsyncMock(
            side_effect=lambda *_: on_kill(runtime, session)
        )
    plugin, started, cancel = _recording_plugin(monkeypatch)
    if swap:
        await plugin.apply_model(runtime, session, model="opus")
    else:
        await plugin.restore_session(runtime, session)
    copy_file = config / "projects" / encode_project_dir(CWD) / f"{C}.jsonl"
    boundary = script.copy_boundary(str(copy_file), C)
    return _Relaunch(runtime, started, cancel, plugin, boundary)


def _resumed(runtime: MagicMock) -> list[str]:
    return runtime._command_for_backend.call_args.args[1][:2]


def _copy_notes(runtime: MagicMock) -> list[str]:
    """The notes recorded about a move onto a copy."""
    return [
        text
        for call in runtime._record_system_event.call_args_list
        if "copy of its conversation" in (text := call.args[1])
    ]


COPY_NOTE = f"Claude moved this session to a copy of its conversation (thread {C})"


async def test_boot_restore_follows_a_live_process_onto_its_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _restore(tmp_path, monkeypatch, registry=(C, TMUX))

    (tailer,) = run.started
    assert run.boundary is not None
    assert tailer["thread_id"] == C
    assert tailer["copy"] == CopyRead(C, boundary=run.boundary)
    written = run.runtime.update_session_fields.await_args.kwargs
    assert written["transport_state"]["thread_id"] == C
    assert written["transport_state"]["pid"] == PID
    # The copy carries the conversation and its context.
    assert "context_usage" not in written
    assert _copy_notes(run.runtime) == [COPY_NOTE]


async def test_boot_restore_keeps_what_another_writer_added_during_the_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    session = _session(launch_env={"CLAUDE_CONFIG_DIR": str(config)})
    runtime = _restore_runtime(session)
    plugin, started, _ = _recording_plugin(monkeypatch)

    async def lookup(*args: Any, **kwargs: Any) -> CopyRead:
        state = {**session.transport_state, "added_meanwhile": "yes"}
        runtime.get_session.return_value = session.model_copy(
            update={"transport_state": state}
        )
        return CopyRead(C)

    monkeypatch.setattr(plugin, "_restore_copy", lookup)

    await plugin.restore_session(runtime, session)

    written = runtime.update_session_fields.await_args.kwargs["transport_state"]
    assert written["added_meanwhile"] == "yes"
    assert written["thread_id"] == C


@pytest.mark.parametrize(
    ("registry", "owned"),
    [
        # Another copy exists, but the registry says this pane still writes P.
        ((P, TMUX), False),
        ((C, "other:@3.%7"), False),
        ((C, TMUX), True),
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
    assert _copy_notes(run.runtime) == []


@pytest.mark.parametrize("swap", [False, True], ids=["exited reattach", "control swap"])
async def test_a_relaunch_resumes_the_copy_and_reads_its_own_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, swap: bool
) -> None:
    exists = _cli_finds(monkeypatch, P, C)

    run = await _restore(
        tmp_path,
        monkeypatch,
        status=SessionStatus.IDLE if swap else SessionStatus.EXITED,
        registry=(C, TMUX) if swap else None,
        swap=swap,
    )

    assert _resumed(run.runtime) == ["--resume", C]
    stored = run.runtime.storage.update_session.call_args.kwargs["transport_state"]
    assert stored["thread_id"] == C
    (tailer,) = run.started
    assert tailer["thread_id"] == C
    assert tailer["copy"] == CopyRead(C, (), True, run.boundary)
    assert _asked(exists) == [C]  # the one check, of the thread it resumes
    assert _copy_notes(run.runtime) == [COPY_NOTE]
    # A control swap resolves the copy after the old tailer was cancelled, so
    # nothing followed under it.
    assert run.cancel.await_count == int(swap)


@pytest.mark.parametrize(
    ("status", "registry"),
    [(SessionStatus.EXITED, None), (SessionStatus.IDLE, (C, TMUX))],
    ids=["exited reattach", "boot restore"],
)
async def test_a_restore_re_points_a_copy_that_compacted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: SessionStatus,
    registry: tuple[str, str] | None,
) -> None:
    run = await _restore(
        tmp_path, monkeypatch, status=status, registry=registry, compacted=True
    )

    (tailer,) = run.started
    assert tailer["thread_id"] == C and tailer["copy"] is not None
    assert _copy_notes(run.runtime) == [COPY_NOTE]


async def test_exited_reattach_stays_on_a_thread_written_after_its_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _restore(
        tmp_path, monkeypatch, status=SessionStatus.EXITED, copy_age=7200.0
    )

    assert _resumed(run.runtime) == ["--resume", P]
    assert run.started[0]["start_at_end"] is True and run.started[0]["copy"] is None
    assert _copy_notes(run.runtime) == []


async def test_exited_reattach_does_not_take_a_copy_another_session_runs_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _restore(
        tmp_path, monkeypatch, status=SessionStatus.EXITED, others=[_other(C)]
    )

    assert _resumed(run.runtime) == ["--resume", P]
    assert run.started[0]["copy"] is None
    assert _copy_notes(run.runtime) == []


@pytest.mark.parametrize("swap", [False, True], ids=["exited reattach", "control swap"])
async def test_a_copy_the_cli_cannot_resume_falls_back_to_its_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, swap: bool
) -> None:
    exists = _cli_finds(monkeypatch, P)

    run = await _restore(
        tmp_path,
        monkeypatch,
        status=SessionStatus.IDLE if swap else SessionStatus.EXITED,
        registry=(C, TMUX) if swap else None,
        swap=swap,
    )

    assert _resumed(run.runtime) == ["--resume", P]
    (tailer,) = run.started
    assert tailer["thread_id"] == P and tailer["copy"] is None
    assert tailer["start_at_end"] is True
    assert _asked(exists) == [C, P]  # each thread checked once
    assert _copy_notes(run.runtime) == []


def _exit_process(runtime: MagicMock, session: SessionRecord) -> None:
    """What killing the pane does to the process's registry entry."""
    config = Path(session.launch_env["CLAUDE_CONFIG_DIR"])
    (config / "sessions" / f"{PID}.json").unlink()


async def test_a_control_swap_reads_the_registry_before_the_process_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _restore(
        tmp_path, monkeypatch, swap=True, registry=(C, TMUX), on_kill=_exit_process
    )

    assert _resumed(run.runtime) == ["--resume", C]
    assert run.started[0]["copy"] == CopyRead(C, (), True, run.boundary)


@pytest.mark.parametrize(
    "registry",
    [None, (C, TMUX)],
    ids=["registry on the parent", "registry on the copy"],
)
async def test_a_control_swap_resumes_the_thread_a_live_follow_moved_to(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    registry: tuple[str, str] | None,
) -> None:
    def follow(runtime: MagicMock, session: SessionRecord) -> None:
        """The tailer's tick moves the session while the pane is being killed."""
        state = {**session.transport_state, "thread_id": C}
        runtime.get_session.return_value = session.model_copy(
            update={"transport_state": state}
        )

    run = await _restore(
        tmp_path, monkeypatch, swap=True, registry=registry, on_kill=follow
    )

    assert _resumed(run.runtime) == ["--resume", C]
    stored = run.runtime.storage.update_session.call_args.kwargs["transport_state"]
    assert stored["thread_id"] == C
    # The follow noted the copy; the relaunch has nothing more to say about it.
    assert run.started[0]["copy"] is None
    assert _copy_notes(run.runtime) == []


async def test_a_control_swap_on_a_remote_target_searches_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _remote_copy_of_p(monkeypatch)
    _cli_finds(monkeypatch, P, C)

    run = await _restore(tmp_path, monkeypatch, swap=True, remote=True)

    assert _resumed(run.runtime) == ["--resume", C]
    assert run.started[0]["copy"] == CopyRead(C, (), True, REMOTE_BOUNDARY)
    assert _copy_notes(run.runtime) == [COPY_NOTE]


async def test_boot_restore_of_a_remote_session_finds_its_copy_by_lineage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _remote_copy_of_p(monkeypatch)

    run = await _restore(tmp_path, monkeypatch, remote=True)

    assert run.started[0]["thread_id"] == C
    assert run.started[0]["copy"] == CopyRead(C, boundary=REMOTE_BOUNDARY)


@pytest.mark.parametrize(
    ("status", "registry", "swap", "quiet"),
    [
        (SessionStatus.IDLE, (C, TMUX), False, False),
        (SessionStatus.EXITED, None, False, True),
        (SessionStatus.IDLE, (C, TMUX), True, True),
    ],
    ids=["boot restore", "exited reattach", "control swap"],
)
async def test_a_restore_starts_the_tailer_on_the_copys_own_records(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: SessionStatus,
    registry: tuple[str, str] | None,
    swap: bool,
    quiet: bool,
) -> None:
    run = await _restore(
        tmp_path, monkeypatch, status=status, registry=registry, swap=swap
    )

    tailer = run.tailer
    assert tailer["start_at_end"] is False
    # A relaunched process sets the status itself, so what is on disk sets none.
    assert tailer["quiet_history"] is quiet
    assert tailer["replay_hops"] == []
    assert tailer["source"]._path.name == f"{C}.jsonl"
    # The lookup that found the copy saw where its own records start.
    assert run.boundary is not None
    assert tailer["copy_boundary"]() == run.boundary


@pytest.mark.parametrize(
    ("status", "registry", "swap", "lookup"),
    [
        (SessionStatus.EXITED, None, False, "find_copy_successors"),
        (SessionStatus.IDLE, (C, TMUX), False, "live_thread_id"),
        (SessionStatus.IDLE, (C, TMUX), True, "live_thread_id"),
    ],
    ids=["exited reattach", "boot restore", "control swap"],
)
async def test_a_copy_lookup_that_fails_leaves_the_session_on_its_thread(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    status: SessionStatus,
    registry: tuple[str, str] | None,
    swap: bool,
    lookup: str,
) -> None:
    def fails(self: Any, *args: Any) -> None:
        raise OSError("the config dir is gone")

    monkeypatch.setattr(LocalTranscriptByteSource, lookup, fails)

    with caplog.at_level(logging.WARNING):
        run = await _restore(
            tmp_path, monkeypatch, status=status, registry=registry, swap=swap
        )

    (tailer,) = run.started
    assert tailer["thread_id"] == P and tailer["copy"] is None
    assert "copy lookup failed" in caplog.text
    assert _copy_notes(run.runtime) == []


async def test_a_walk_over_copies_of_copies_stops_at_the_most_it_visits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(thread_copies, "_MAX_COPIES", 3)
    threads = [P, *(f"{i:08d}-0000-0000-0000-000000000000" for i in range(10))]

    class _Chain:
        def __init__(self) -> None:
            self.asked: list[str] = []

        def find_copy_successors(self, parent: str) -> list[CopyCandidate]:
            self.asked.append(parent)
            at = threads.index(parent)
            return [CopyCandidate(threads[at + 1], float(at))]

    chain = _Chain()

    assert await newest_copy_hops(chain, P, _never) == [
        Hop(thread) for thread in threads[1:4]
    ]
    assert chain.asked == threads[:3]


async def test_a_copy_reached_through_two_parents_is_walked_once() -> None:
    first, second, shared = (f"{i}" * 8 + "-0000-0000-0000-000000000000" for i in "abc")

    class _Diamond:
        def __init__(self) -> None:
            self.asked: list[str] = []

        def find_copy_successors(self, parent: str) -> list[CopyCandidate]:
            self.asked.append(parent)
            return {
                P: [CopyCandidate(first, 1.0), CopyCandidate(second, 2.0)],
                first: [CopyCandidate(shared, 3.0)],
                second: [CopyCandidate(shared, 3.0)],
            }.get(parent, [])

    diamond = _Diamond()

    assert await newest_copy_hops(diamond, P, _never) == [Hop(first), Hop(shared)]
    assert diamond.asked.count(shared) == 1


def test_a_thread_is_owned_by_another_session_but_not_by_the_asking_one() -> None:
    mine = MagicMock(id="s1", transport_state={"thread_id": P})
    other = MagicMock(id="s2", transport_state={"thread_id": D})
    owned = OwnedThreads(lambda: [mine, other], "s1")

    assert owned(D) is True
    assert owned(P) is False


class _ThreadSource:
    """A copy source that records the threads its lookups run on."""

    def __init__(self) -> None:
        self.threads: dict[str, int] = {}

    def live_thread_id(self, pid: int, pane: str | None) -> str | None:
        self.threads["live_thread_id"] = threading.get_ident()
        return C

    def thread_lineage(self, thread_id: str) -> ThreadLineage | None:
        self.threads["thread_lineage"] = threading.get_ident()
        return ThreadLineage(True, LINEAGE_C)

    def find_copy_successors(self, parent_thread_id: str) -> list[CopyCandidate]:
        self.threads["find_copy_successors"] = threading.get_ident()
        return []


async def test_the_copy_lookups_run_off_the_event_loop() -> None:
    source = _ThreadSource()
    seen = source.threads
    loop_thread = threading.get_ident()
    file = _FileSource()
    file.append(*_turn("old", tag=P), derived(C, (P, "branch")))

    def boundary() -> int:
        seen["copy_boundary"] = threading.get_ident()
        return file.size

    await process_hops(source, P, PID, "%0", CopyWatch(), _never)
    await newest_copy_hops(source, P, _never)
    await TranscriptTailer(
        "s1", file, _runtime(), MagicMock(), copy_boundary=boundary
    )._drain()

    assert seen.keys() == {
        "live_thread_id",
        "thread_lineage",
        "find_copy_successors",
        "copy_boundary",
    }
    assert loop_thread not in seen.values()
