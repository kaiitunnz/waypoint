"""Unit tests for claude_tty transcript byte sources."""

import os
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from claude_tty_transcripts import jsonl, listed, prompt, use
from waypoint.backends.claude_tty import byte_source as bs
from waypoint.backends.claude_tty import pending_calls as pending_calls_mod
from waypoint.backends.claude_tty.byte_source import (
    READ_LIMIT,
    LocalTranscriptByteSource,
    RemoteClaudeTranscriptByteSource,
)
from waypoint.backends.claude_tty.pending_calls import TranscriptCalls
from waypoint.backends.transcript_fs_remote import (
    RemoteMissing,
    RemoteRead,
    RemoteStat,
)
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.schemas import SessionRecord, SessionSource, SessionStatus

TID = "11111111-1111-1111-1111-111111111111"
CWD = "/repo/app"
MOVED_CWD = "/repo/app/.claude/worktrees/w"


def _session(cwd: str = CWD) -> SessionRecord:
    now = datetime.now(UTC)
    return SessionRecord(
        id="s1",
        backend="claude_code",
        source=SessionSource.MANAGED,
        transport="claude_tty",
        title="t",
        cwd=cwd,
        status=SessionStatus.IDLE,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/r",
        structured_log_path="/e",
        transport_state={"thread_id": TID},
    )


def _launch_target() -> SshLaunchTargetConfig:
    return SshLaunchTargetConfig(
        id="remote-1", name="Remote", ssh_destination="host", ssh_bin="/bin/sh"
    )


# ── Local source ─────────────────────────────────────────────────────────────


def _project_file(config_dir: Path, cwd: str = MOVED_CWD) -> Path:
    path = bs.transcript_path(cwd, TID, str(config_dir))
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _local_source(config_dir: Path) -> tuple[LocalTranscriptByteSource, Path]:
    source = LocalTranscriptByteSource(CWD, TID, str(config_dir))
    return source, _project_file(config_dir, CWD)


def test_local_missing_file_is_unobserved(tmp_path: Path) -> None:
    src, _ = _local_source(tmp_path)
    read = src.read_from(0)
    assert read.observed is False


def test_local_reads_data_size_identity(tmp_path: Path) -> None:
    src, path = _local_source(tmp_path)
    path.write_bytes(b"line one\nline two\n")
    read = src.read_from(0)
    assert read.observed is True
    assert read.data == b"line one\nline two\n"
    assert read.size == 18
    st = path.stat()
    assert read.identity == (st.st_dev, st.st_ino)


def test_local_honors_offset(tmp_path: Path) -> None:
    src, path = _local_source(tmp_path)
    path.write_bytes(b"0123456789")
    read = src.read_from(4)
    assert read.data == b"456789"


def test_local_reads_at_most_the_read_limit_and_the_next_read_continues(
    tmp_path: Path,
) -> None:
    src, path = _local_source(tmp_path)
    data = bytes(range(256)) * (READ_LIMIT * 5 // 2 // 256)
    path.write_bytes(data)

    chunks: list[bytes] = []
    while (read := src.read_from(sum(map(len, chunks)))).data:
        chunks.append(read.data)
        assert read.size == len(data)

    assert [len(chunk) for chunk in chunks] == [READ_LIMIT, READ_LIMIT, READ_LIMIT // 2]
    assert b"".join(chunks) == data


def test_local_metadata_only_does_not_read_body(tmp_path: Path) -> None:
    src, path = _local_source(tmp_path)
    path.write_bytes(b"0123456789")
    read = src.read_from(0, metadata_only=True)
    assert read.observed is True
    assert read.data == b""
    assert read.size == 10
    assert read.identity is not None


# ── Local source: a transcript Claude moved ──────────────────────────────────


def test_local_follows_a_moved_transcript_from_the_same_offset(tmp_path: Path) -> None:
    src, path = _local_source(tmp_path)
    path.write_bytes(b"one\n")
    first = src.read_from(0)
    moved = _project_file(tmp_path)
    path.rename(moved)
    with moved.open("ab") as fh:
        fh.write(b"two\n")

    read = src.read_from(4)

    assert read.observed is True
    assert read.data == b"two\n"
    assert read.size == 8
    assert read.identity == first.identity


def test_local_searches_for_a_cwd_too_long_to_name_a_folder(tmp_path: Path) -> None:
    _project_file(tmp_path).write_bytes(b"one\n")
    src = LocalTranscriptByteSource("/" + "x" * 300, TID, str(tmp_path))
    assert src.read_from(0).data == b"one\n"


def test_local_search_runs_only_on_a_miss_and_backs_off(
    tmp_path: Path, monkeypatch
) -> None:
    now = {"t": 100.0}
    monkeypatch.setattr(bs.time, "monotonic", lambda: now["t"])
    searches: list[str] = []
    real = bs.local_claude_thread_artifacts

    def counting(thread_id: str, config_dir: str | None = None) -> list[Path]:
        searches.append(thread_id)
        return real(thread_id, config_dir)

    monkeypatch.setattr(bs, "local_claude_thread_artifacts", counting)
    src, path = _local_source(tmp_path)

    # No transcript yet: one search, then none until the backoff elapses.
    for _ in range(5):
        assert src.read_from(0).observed is False
    assert len(searches) == 1
    now["t"] += 1.0
    src.read_from(0)
    assert len(searches) == 2
    for _ in range(10):
        now["t"] += 20.0
        src.read_from(0)
    # The backoff is capped at 10 seconds.
    searches.clear()
    now["t"] += 9.0
    src.read_from(0)
    assert searches == []
    now["t"] += 1.0
    src.read_from(0)
    assert len(searches) == 1

    # Reading the file at its known path never searches.
    path.write_bytes(b"one\n")
    searches.clear()
    for _ in range(5):
        assert src.read_from(0).observed is True
    assert searches == []

    # The next miss searches at once.
    path.rename(_project_file(tmp_path))
    assert src.read_from(4).observed is True
    assert len(searches) == 1


def test_local_finds_a_transcript_that_reappears_after_the_backoff(
    tmp_path: Path, monkeypatch
) -> None:
    now = {"t": 100.0}
    monkeypatch.setattr(bs.time, "monotonic", lambda: now["t"])
    src, path = _local_source(tmp_path)
    path.write_bytes(b"one\n")
    src.read_from(0)
    parked = tmp_path / "parked"
    path.rename(parked)
    assert src.read_from(4).observed is False

    parked.rename(_project_file(tmp_path))
    assert src.read_from(4).observed is False  # still backing off
    now["t"] += 1.0
    read = src.read_from(4)
    assert read.observed is True
    assert read.data == b""
    assert read.size == 4


def test_local_forced_read_ignores_the_search_backoff(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(bs.time, "monotonic", lambda: 100.0)
    src, _ = _local_source(tmp_path)
    assert src.read_from(0).observed is False
    _project_file(tmp_path).write_bytes(b"tail\n")
    assert src.read_from(0).observed is False
    assert src.read_from(0, force=True).data == b"tail\n"


def test_local_replaced_path_prefers_the_file_it_was_reading(tmp_path: Path) -> None:
    src, path = _local_source(tmp_path)
    path.write_bytes(b"one\n")
    first = src.read_from(0)
    moved = _project_file(tmp_path)
    path.rename(moved)
    path.write_bytes(b"another file\n")

    read = src.read_from(4)

    assert read.identity == first.identity
    assert read.data == b""


def test_local_replaced_transcript_reports_the_new_identity(tmp_path: Path) -> None:
    src, path = _local_source(tmp_path)
    path.write_bytes(b"one\n")
    first = src.read_from(0)
    replacement = tmp_path / "replacement"
    replacement.write_bytes(b"rewritten\n")
    replacement.replace(path)

    read = src.read_from(4)

    assert read.observed is True
    assert read.identity != first.identity


def test_local_skips_a_file_swapped_between_stat_and_open(
    tmp_path: Path, monkeypatch
) -> None:
    src, path = _local_source(tmp_path)
    path.write_bytes(b"one\n")
    other = tmp_path / "other"
    other.write_bytes(b"two\n")
    monkeypatch.setattr(bs.os, "fstat", lambda fd: other.stat())
    assert src.read_from(0).observed is False


def test_local_ambiguous_matches_stay_unobserved(tmp_path: Path) -> None:
    _project_file(tmp_path, "/one").write_bytes(b"a\n")
    _project_file(tmp_path, "/two").write_bytes(b"b\n")
    src, _ = _local_source(tmp_path)
    assert src.read_from(0).observed is False


# ── Remote source ────────────────────────────────────────────────────────────


class _FakeFs:
    def __init__(self) -> None:
        self.glob_result: list[str] = []
        self.read_result: RemoteRead | None = None
        # When set, reads are answered per path (a path not in it is missing).
        self.by_path: dict[str, RemoteRead] | None = None
        self.glob_calls = 0
        self.read_calls: list[tuple[str, int, int]] = []
        self.expand: dict[str, str] = {}
        # When set, a host's files: reads are cut to the range asked for, and
        # globs are answered per pattern.
        self.files: dict[str, bytes] | None = None
        self.globs: dict[str, list[str]] = {}
        # Glob patterns the host cannot be asked about.
        self.unreachable: set[str] = set()
        # Modification times by path; 0 when not set.
        self.mtimes: dict[str, int] = {}
        # The most bytes a read can carry before it fails, as a slow link does.
        self.max_read: int | None = None

    def glob(self, root: str, pattern: str) -> list[str]:
        self.glob_calls += 1
        self.last_config_dir = root
        self.last_pattern = pattern
        if self.files is not None:
            return list(self.globs.get(pattern, []))
        return list(self.glob_result)

    def glob_stat(self, root: str, pattern: str) -> list[RemoteStat] | None:
        if pattern in self.unreachable:
            return None
        assert self.files is not None
        return [
            RemoteStat(path, len(self.files[path]), self.mtimes.get(path, 0))
            for path in self.glob(root, pattern)
            if path in self.files
        ]

    def read_range(
        self, path: str, offset: int, limit: int
    ) -> RemoteRead | RemoteMissing | None:
        self.read_calls.append((path, offset, limit))
        if self.files is not None:
            if (data := self.files.get(path)) is None:
                return RemoteMissing()
            window = data[offset : offset + limit]
            if self.max_read is not None and len(window) > self.max_read:
                return None
            return RemoteRead(
                data=window, size=len(data), device=1, inode=1, mtime_ns=0
            )
        if self.by_path is not None:
            return self.by_path.get(path, RemoteMissing())
        return self.read_result

    def expanduser(self, path: str) -> str:
        return self.expand.get(path, path)


def _remote_source(
    fs: _FakeFs, session: SessionRecord, config_dir: str | None = None
) -> RemoteClaudeTranscriptByteSource:
    runtime = MagicMock()
    runtime.storage.get_session.return_value = session
    src = RemoteClaudeTranscriptByteSource(
        runtime, session.id, TID, _launch_target(), config_dir
    )
    src._fs = fs  # type: ignore[assignment]
    return src


def test_remote_discovery_miss_is_unobserved_steady(monkeypatch) -> None:
    monkeypatch.setattr(bs.time, "monotonic", lambda: 100.0)
    fs = _FakeFs()  # empty glob result
    src = _remote_source(fs, _session())
    read = src.read_from(0)
    assert read.observed is False
    assert fs.glob_calls == 1
    # steady cadence: next read ~1s out
    assert src._next_read_at == 101.0


def test_remote_resolves_then_reads(monkeypatch) -> None:
    monkeypatch.setattr(bs.time, "monotonic", lambda: 0.0)
    fs = _FakeFs()
    fs.glob_result = ["/home/u/.claude/projects/-repo-app/" + TID + ".jsonl"]
    fs.read_result = RemoteRead(data=b"hello\n", size=6, device=1, inode=2, mtime_ns=0)
    src = _remote_source(fs, _session())
    read = src.read_from(0)
    assert read.observed is True
    assert read.data == b"hello\n"
    assert read.size == 6
    assert read.identity == (1, 2)
    # path cached: a second read does not re-glob
    src._next_read_at = 0.0
    src.read_from(6)
    assert fs.glob_calls == 1
    assert fs.read_calls[-1] == (fs.glob_result[0], 6, 256 * 1024)


def test_remote_resolves_its_own_thread_not_the_sessions(monkeypatch) -> None:
    # After a /clear rebind the session names the successor, but the old
    # tailer's source must keep reading the thread it was built for.
    monkeypatch.setattr(bs.time, "monotonic", lambda: 0.0)
    session = _session()
    session.transport_state["thread_id"] = "22222222-2222-2222-2222-222222222222"
    fs = _FakeFs()
    _remote_source(fs, session).read_from(0)
    assert fs.last_pattern == f"projects/*/{TID}.jsonl"


def test_remote_multi_match_refuses(monkeypatch) -> None:
    monkeypatch.setattr(bs.time, "monotonic", lambda: 0.0)
    fs = _FakeFs()
    fs.glob_result = ["/a/" + TID + ".jsonl", "/b/" + TID + ".jsonl"]
    src = _remote_source(fs, _session())
    read = src.read_from(0)
    assert read.observed is False
    assert src._path is None


def test_remote_read_none_backs_off(monkeypatch) -> None:
    t = {"now": 0.0}
    monkeypatch.setattr(bs.time, "monotonic", lambda: t["now"])
    fs = _FakeFs()
    fs.glob_result = ["/p/" + TID + ".jsonl"]
    fs.read_result = None  # read failure
    src = _remote_source(fs, _session())
    src.read_from(0)
    first = src._next_read_at
    t["now"] = first
    src.read_from(0)
    second = src._next_read_at
    # exponential: second interval strictly larger than the first
    assert (second - t["now"]) > (first - 0.0)


def test_remote_backoff_capped(monkeypatch) -> None:
    t = {"now": 0.0}
    monkeypatch.setattr(bs.time, "monotonic", lambda: t["now"])
    fs = _FakeFs()
    fs.glob_result = ["/p/" + TID + ".jsonl"]
    fs.read_result = None
    src = _remote_source(fs, _session())
    for _ in range(20):
        t["now"] = src._next_read_at
        src.read_from(0)
    assert src._backoff <= 10.0


def test_remote_cadence_throttles(monkeypatch) -> None:
    t = {"now": 0.0}
    monkeypatch.setattr(bs.time, "monotonic", lambda: t["now"])
    fs = _FakeFs()
    fs.glob_result = ["/p/" + TID + ".jsonl"]
    fs.read_result = RemoteRead(data=b"", size=0, device=1, inode=2, mtime_ns=0)
    src = _remote_source(fs, _session())
    src.read_from(0)
    calls_after_first = len(fs.read_calls)
    # within the interval, a non-forced read is throttled (no SSH)
    t["now"] = src._next_read_at - 0.01
    read = src.read_from(0)
    assert read.observed is False
    assert len(fs.read_calls) == calls_after_first
    # force bypasses the gate
    read = src.read_from(0, force=True)
    assert read.observed is True
    assert len(fs.read_calls) == calls_after_first + 1


def test_remote_metadata_only_uses_zero_limit(monkeypatch) -> None:
    monkeypatch.setattr(bs.time, "monotonic", lambda: 0.0)
    fs = _FakeFs()
    fs.glob_result = ["/p/" + TID + ".jsonl"]
    fs.read_result = RemoteRead(data=b"", size=42, device=1, inode=2, mtime_ns=0)
    src = _remote_source(fs, _session())
    read = src.read_from(0, metadata_only=True)
    assert read.observed is True
    assert read.size == 42
    assert fs.read_calls[-1][2] == 0  # limit


def test_a_remote_files_stamp_is_read_without_its_content() -> None:
    fs = _FakeFs()
    fs.by_path = {
        "/p/notes.txt": RemoteRead(data=b"", size=42, device=1, inode=2, mtime_ns=7)
    }
    src = _remote_source(fs, _session())

    assert src.file_stamp("/p/notes.txt") == bs.FileStamp(42, 7)
    assert fs.read_calls[-1][2] == 0  # limit
    assert src.file_stamp("/p/gone.txt") is None


def test_remote_config_root_default(monkeypatch) -> None:
    monkeypatch.setattr(bs.time, "monotonic", lambda: 0.0)
    fs = _FakeFs()
    src = _remote_source(fs, _session(), config_dir=None)
    src.read_from(0)
    assert fs.last_config_dir == "~/.claude"


def test_remote_config_root_absolute(monkeypatch) -> None:
    monkeypatch.setattr(bs.time, "monotonic", lambda: 0.0)
    fs = _FakeFs()
    src = _remote_source(fs, _session(), config_dir="/home/u/.claude-work")
    src.read_from(0)
    assert fs.last_config_dir == "/home/u/.claude-work"


def test_remote_config_root_relative_joins_remote_cwd(monkeypatch) -> None:
    monkeypatch.setattr(bs.time, "monotonic", lambda: 0.0)
    fs = _FakeFs()
    fs.expand["~/repo"] = "/home/u/repo"
    src = _remote_source(fs, _session(cwd="~/repo"), config_dir=".claude-rel")
    src.read_from(0)
    assert fs.last_config_dir == "/home/u/repo/.claude-rel"


def test_remote_failed_read_does_not_search_again(monkeypatch) -> None:
    monkeypatch.setattr(bs.time, "monotonic", lambda: 0.0)
    fs = _FakeFs()
    fs.glob_result = [f"/p/{TID}.jsonl"]
    fs.read_result = RemoteRead(data=b"one\n", size=4, device=1, inode=2, mtime_ns=0)
    src = _remote_source(fs, _session())
    src.read_from(0)

    fs.read_result = None  # the host could not be asked
    src._next_read_at = 0.0
    assert src.read_from(4).observed is False

    assert fs.glob_calls == 1
    assert len(fs.read_calls) == 2


def test_remote_follows_a_moved_transcript(monkeypatch) -> None:
    monkeypatch.setattr(bs.time, "monotonic", lambda: 0.0)
    old, new = f"/p/old/{TID}.jsonl", f"/p/new/{TID}.jsonl"
    fs = _FakeFs()
    fs.glob_result = [old]
    fs.by_path = {old: RemoteRead(data=b"one\n", size=4, device=1, inode=2, mtime_ns=0)}
    src = _remote_source(fs, _session())
    src.read_from(0)

    fs.glob_result = [new]
    fs.by_path = {new: RemoteRead(data=b"two\n", size=8, device=1, inode=2, mtime_ns=0)}
    src._next_read_at = 0.0
    read = src.read_from(4)

    assert read.data == b"two\n"
    assert read.identity == (1, 2)
    assert fs.read_calls[-1] == (new, 4, 256 * 1024)
    assert src._backoff == 1.0


def test_remote_keeps_its_path_when_a_search_finds_nothing(monkeypatch) -> None:
    monkeypatch.setattr(bs.time, "monotonic", lambda: 0.0)
    old = f"/p/old/{TID}.jsonl"
    fs = _FakeFs()
    fs.glob_result = [old]
    fs.by_path = {old: RemoteRead(data=b"", size=4, device=1, inode=2, mtime_ns=0)}
    src = _remote_source(fs, _session())
    src.read_from(0)

    fs.glob_result, fs.by_path = [], {}
    src._next_read_at = 0.0
    assert src.read_from(4).observed is False
    assert src._path == old
    assert src._backoff > 1.0


def test_remote_replaced_path_prefers_the_file_it_was_reading(monkeypatch) -> None:
    monkeypatch.setattr(bs.time, "monotonic", lambda: 0.0)
    old, new = f"/p/old/{TID}.jsonl", f"/p/new/{TID}.jsonl"
    original = RemoteRead(data=b"one\n", size=4, device=1, inode=2, mtime_ns=0)
    fs = _FakeFs()
    fs.glob_result = [old]
    fs.by_path = {old: original}
    src = _remote_source(fs, _session())
    src.read_from(0)

    fs.glob_result = [old, new]
    fs.by_path = {
        old: RemoteRead(data=b"other", size=5, device=1, inode=9, mtime_ns=0),
        new: original,
    }
    src._next_read_at = 0.0
    read = src.read_from(4)

    assert read.identity == (1, 2)
    assert src._path == new


def test_remote_relative_config_dir_stays_on_the_launch_folder(monkeypatch) -> None:
    monkeypatch.setattr(bs.time, "monotonic", lambda: 0.0)
    session = _session(cwd="/repo/app/.claude/worktrees/w")
    session.transport_state["launch_cwd"] = "/repo/app"
    fs = _FakeFs()
    _remote_source(fs, session, config_dir=".claude-rel").read_from(0)
    assert fs.last_config_dir == "/repo/app/.claude-rel"


def test_remote_exception_does_not_raise(monkeypatch) -> None:
    monkeypatch.setattr(bs.time, "monotonic", lambda: 0.0)
    fs = _FakeFs()

    def _boom(*a: object, **k: object) -> list[str]:
        raise RuntimeError("ssh exploded")

    fs.glob = _boom  # type: ignore[method-assign]
    src = _remote_source(fs, _session())
    read = src.read_from(0)  # must not raise
    assert read.observed is False
    assert src._backoff > 1.0  # error backoff engaged


# ── source selection at the plugin boundary ──────────────────────────────────


def _capture_source(monkeypatch, **start_kwargs) -> object:
    from waypoint.backends.claude_tty import plugin as plugin_mod

    captured: dict[str, object] = {}

    class _FakeTailer:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

        def run(self) -> None:  # pragma: no cover - never awaited
            return None

    monkeypatch.setattr(plugin_mod, "TranscriptTailer", _FakeTailer)
    monkeypatch.setattr(plugin_mod.asyncio, "create_task", lambda coro: MagicMock())
    plugin = plugin_mod.ClaudeTtyPlugin()
    plugin._start_tailer(MagicMock(), "s1", TID, "/repo/app", **start_kwargs)
    return captured["source"]


def test_start_tailer_builds_local_source_without_target(monkeypatch) -> None:
    source = _capture_source(monkeypatch, config_dir="/cfg", launch_target=None)
    assert isinstance(source, bs.LocalTranscriptByteSource)


def test_start_tailer_builds_remote_source_with_target(monkeypatch) -> None:
    source = _capture_source(
        monkeypatch, config_dir="/home/u/.claude-work", launch_target=_launch_target()
    )
    assert isinstance(source, bs.RemoteClaudeTranscriptByteSource)
    assert source._config_dir == "/home/u/.claude-work"
    assert source._launch_target_id == "remote-1"


def test_local_read_whole_refuses_what_is_no_regular_file(tmp_path: Path) -> None:
    pipe = tmp_path / "pipe"
    os.mkfifo(pipe)
    source = LocalTranscriptByteSource(CWD, TID, None)
    assert source.read_whole(str(pipe), 10) is None
    assert source.read_whole(str(tmp_path), 10) is None


def test_remote_reads_the_files_around_the_transcript() -> None:
    base = f"/home/u/.claude/projects/p/{TID}"
    subagent = f"{base}/subagents/agent-a1.jsonl"
    fs = _FakeFs()
    fs.files = {
        f"{base}.jsonl": jsonl(use("main-1", "Bash", {"command": "ls"})),
        subagent: jsonl(use("sub-1", "Bash", {"command": "pwd"})),
        f"{base}/subagents/agent-a1.meta.json": b'{"agentType": "general-purpose"}',
        "/home/u/.claude/plans/p.md": b"0123456789",
    }
    fs.globs = {
        f"projects/*/{TID}.jsonl": [f"{base}.jsonl"],
        "agent-*": [subagent, f"{base}/subagents/agent-a1.meta.json"],
    }
    fs.expand = {"~": "/home/u"}
    source = _remote_source(fs, _session())
    calls = TranscriptCalls(source)

    assert [(c.tool_use_id, c.home) for c in listed(calls)] == [("main-1", "/home/u")]
    assert [c.tool_use_id for c in listed(calls, "general-purpose")] == ["sub-1"]
    plan = "/home/u/.claude/plans/p.md"
    assert source.read_whole(plan, 40) == b"0123456789"
    assert source.read_whole(plan, 4) is None
    missing = "/home/u/.claude/plans/missing.md"
    assert source.read_whole(missing, 4) is bs.Absent.ABSENT

    # One of the two listings fails: what the other found is not the whole set.
    fs.unreachable = {"workflows/*/agent-*"}
    assert source.list_subagents() is None
    assert calls.candidates("general-purpose", source.list_subagents) is None


def test_a_remote_look_reads_only_what_changed() -> None:
    base = f"/home/u/.claude/projects/p/{TID}"
    main = f"{base}.jsonl"
    live, done = (f"{base}/subagents/agent-{n}" for n in ("live", "done"))
    fs = _FakeFs()
    fs.files = {
        main: jsonl(use("main-1", "Bash", {"command": "ls"})),
        f"{live}.jsonl": jsonl(use("sub-1", "Bash", {"command": "pwd"})),
        f"{live}.meta.json": b'{"agentType": "general-purpose"}',
        f"{done}.jsonl": jsonl(use("old", "Bash", {"command": "id"})),
        f"{done}.meta.json": b'{"agentType": "general-purpose", "finished": true}',
    }
    fs.globs = {
        f"projects/*/{TID}.jsonl": [main],
        "agent-*": [path for path in fs.files if "/subagents/" in path],
    }
    calls = TranscriptCalls(_remote_source(fs, _session()))

    def found(agent: str | None) -> list[str]:
        return [c.key for c in listed(calls, agent)]

    assert found(None) == ["main-1"]
    assert found("general-purpose") == ["sub-1"]

    # Nothing changed: no meta or subagent transcript is read again, and the
    # main transcript is asked only for what follows what was read.
    fs.read_calls.clear()
    assert found("general-purpose") == ["sub-1"]
    assert fs.read_calls == []
    assert found(None) == ["main-1"]
    assert [(path, offset) for path, offset, _ in fs.read_calls] == [
        (main, len(fs.files[main]))
    ]

    # A resumed agent's meta is rewritten and its transcript grows.
    fs.files[f"{done}.meta.json"] = b'{"agentType": "general-purpose"}'
    seen = len(fs.files[f"{done}.jsonl"])
    fs.files[f"{done}.jsonl"] += jsonl(use("new", "Bash", {"command": "w"}, "msg-2"))
    fs.read_calls.clear()
    assert sorted(found("general-purpose")) == ["new", "sub-1"]
    assert {path for path, _, _ in fs.read_calls} == {
        f"{done}.meta.json",
        f"{done}.jsonl",
    }
    assert seen < len(fs.files[f"{done}.jsonl"])


def test_a_catch_up_the_link_cannot_carry_starts_from_the_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pending_calls_mod, "_FIRST_WINDOW", 4096)
    main = f"/home/u/.claude/projects/p/{TID}.jsonl"
    fs = _FakeFs()
    fs.files = {main: jsonl(use("a", "Bash", {"command": "ls"}))}
    fs.globs = {f"projects/*/{TID}.jsonl": [main]}
    calls = TranscriptCalls(_remote_source(fs, _session()))
    assert [c.tool_use_id for c in listed(calls)] == ["a"]

    fs.max_read = 8192
    fs.files[main] += jsonl(
        prompt("p" * 20000), use("b", "Bash", {"command": "ls"}, msg="msg-2")
    )
    assert [c.tool_use_id for c in listed(calls)] == ["b"]

    # Caught up: only what follows is asked for again.
    fs.read_calls.clear()
    assert [c.tool_use_id for c in listed(calls)] == ["b"]
    assert [offset for _, offset, _ in fs.read_calls] == [len(fs.files[main])]
