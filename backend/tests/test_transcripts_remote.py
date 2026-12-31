"""RemoteTranscriptFilesystem against a fake command-capturing remote (no SSH).

Exercises RemoteTranscriptFilesystem's real argv-building
(``SshLaunchTargetConfig.build_remote_exec_args``) and sentinel/JSON parsing,
with ``subprocess.run`` faked to dispatch the real vendored script
(``transcript_fs_remote_script``) in-process against ``tmp_path`` standing in
for the remote host. Mirrors test_transcripts.py's symlink_shared cases and
copy_thread_on_switch path, but through the remote seam, asserting the
sequence of emitted remote commands and fail-before-destroy ordering.
"""

import asyncio
import contextlib
import io
import json
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from claude_tty_transcripts import pane_launch, tty_runtime
from waypoint.backends import transcript_fs_remote as remote_mod
from waypoint.backends import transcript_fs_remote_script as script_mod
from waypoint.backends.base import BackendPlugin
from waypoint.backends.bootstrap import build_default_registry
from waypoint.backends.claude_code import forking
from waypoint.backends.claude_tty import plugin as tty_plugin
from waypoint.backends.claude_tty.approval_hook import HOOK_STATE_KEY
from waypoint.backends.claude_tty.byte_source import (
    Absent,
    RemoteClaudeTranscriptByteSource,
)
from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin
from waypoint.backends.transcript_fs_remote import (
    FolderListing,
    RemoteMissing,
    RemoteRead,
    RemoteTranscriptFilesystem,
)
from waypoint.backends.transcript_fs_remote_script import TranscriptFormatError
from waypoint.backends.transcripts import (
    ContinuedTranscripts,
    ThreadAvailability,
    TranscriptUnavailableError,
    ensure_symlink_shared,
    ensure_thread_available,
)
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.schemas import SessionRecord, SessionSource, SessionStatus

TID = "11111111-1111-1111-1111-111111111111"


def _launch_target() -> SshLaunchTargetConfig:
    return SshLaunchTargetConfig(
        id="remote-1",
        name="Remote",
        ssh_destination="test-host",
        ssh_bin="/bin/sh",
    )


def _plugin(backend: str) -> BackendPlugin:
    return build_default_registry().get(backend)


def _remote_fork(tmp_path: Path) -> tuple[SessionRecord, Any]:
    """A session on the launch target, and a runtime that forks it."""
    session = _session("claude_code").model_copy(
        update={
            "launch_target_id": "remote-1",
            "launch_env": {"CLAUDE_CONFIG_DIR": str(tmp_path / "config")},
            "transport_state": {"thread_id": TID},
        }
    )
    runtime = SimpleNamespace(
        registry=build_default_registry(),
        _find_launch_target=lambda _: _launch_target(),
    )
    return session, runtime


def _session(backend: str) -> SessionRecord:
    now = datetime.now(UTC)
    return SessionRecord(
        id="s1",
        backend=backend,
        source=SessionSource.MANAGED,
        title="t",
        cwd="/repo/app",
        status=SessionStatus.IDLE,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/r",
        structured_log_path="/e",
        transport_state={"thread_id": TID},
    )


def _write_codex_rollout(config_dir: Path) -> Path:
    day = config_dir / "sessions" / "2026" / "07" / "08"
    day.mkdir(parents=True)
    path = day / f"rollout-2026-07-08T00-00-00-{TID}.jsonl"
    path.write_text("{}")
    return path


def _dispatch_script(op: str, args: tuple[str, ...]) -> bytes:
    """Run the real vendored script's op dispatch in-process, capturing stdout."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        handler = script_mod.OPS.get(op)
        if handler is None:
            script_mod.emit({"error": "unknown op: " + op})
        else:
            try:
                handler(*args)
            except Exception as exc:  # mirror the script's top-level catch-all
                script_mod.emit({"error": "internal: " + repr(exc)})
    return buf.getvalue().encode("utf-8")


class _FakeRemote:
    """Captures every (op, args) RemoteTranscriptFilesystem issues.

    Answers each by running the real vendored script's dispatch against the
    real local filesystem (``tmp_path`` in tests stands in for the remote
    root) — no SSH process, no real network, but genuine script logic and
    genuine argv-building/sentinel-parsing on the ``RemoteTranscriptFilesystem``
    side. ``force_error`` lets a test simulate a remote-side failure for one
    call without touching the filesystem, to test fail-before-destroy.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[tuple[str, tuple[str, ...]]] = []
        self._force_errors: dict[str, str] = {}
        orig_build = SshLaunchTargetConfig.build_remote_exec_args

        def _capturing_build(
            target_self: SshLaunchTargetConfig,
            command: list[str],
            *args: object,
            **kwargs: object,
        ) -> tuple[str, ...]:
            op, op_args = command[2], tuple(command[3:])
            self.calls.append((op, op_args))
            return orig_build(target_self, command, *args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(
            SshLaunchTargetConfig, "build_remote_exec_args", _capturing_build
        )

        def _fake_run(
            argv: tuple[str, ...],
            *,
            input: bytes | None = None,
            capture_output: bool | None = None,
            timeout: float | None = None,
        ) -> subprocess.CompletedProcess[bytes]:
            op, op_args = self.calls[-1]
            if op in self._force_errors:
                message = self._force_errors.pop(op)
                stdout = (
                    remote_mod.SENTINEL + json.dumps({"error": message}) + "\n"
                ).encode("utf-8")
            else:
                stdout = _dispatch_script(op, op_args)
            return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr=b"")

        monkeypatch.setattr(remote_mod.subprocess, "run", _fake_run)

    def force_error(self, op: str, message: str) -> None:
        self._force_errors[op] = message


@pytest.fixture
def fake_remote(monkeypatch: pytest.MonkeyPatch) -> _FakeRemote:
    return _FakeRemote(monkeypatch)


# ── symlink_shared cases (mirrors test_transcripts.py, through the remote FS)


def test_remote_symlink_shared_creates_symlink_when_missing(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    store = tmp_path / "target" / "projects"
    shared = tmp_path / "shared"
    fs = RemoteTranscriptFilesystem(_launch_target())
    ensure_symlink_shared(store, shared, fs=fs)
    assert store.is_symlink()
    assert store.resolve() == shared.resolve()
    assert ("mkdir", (str(shared), "1", "1")) in fake_remote.calls
    assert ("symlink", (str(store), str(shared))) in fake_remote.calls


def test_remote_symlink_shared_idempotent_on_correct_symlink(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    store = tmp_path / "target" / "projects"
    shared = tmp_path / "shared"
    fs = RemoteTranscriptFilesystem(_launch_target())
    ensure_symlink_shared(store, shared, fs=fs)
    fake_remote.calls.clear()
    ensure_symlink_shared(store, shared, fs=fs)  # no error on second run
    assert store.resolve() == shared.resolve()
    assert ("symlink", (str(store), str(shared))) not in fake_remote.calls


def test_remote_symlink_shared_rejects_wrong_symlink(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    store = tmp_path / "target" / "projects"
    store.parent.mkdir(parents=True)
    store.symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    fs = RemoteTranscriptFilesystem(_launch_target())
    with pytest.raises(TranscriptUnavailableError, match="not the configured"):
        ensure_symlink_shared(store, tmp_path / "shared", fs=fs)


def test_remote_symlink_shared_replaces_empty_real_dir(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    store = tmp_path / "target" / "projects"
    store.mkdir(parents=True)
    fs = RemoteTranscriptFilesystem(_launch_target())
    ensure_symlink_shared(store, tmp_path / "shared", fs=fs)
    assert store.is_symlink()
    assert ("rmdir", (str(store),)) in fake_remote.calls


def test_remote_symlink_shared_refuses_nonempty_real_dir(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    store = tmp_path / "target" / "projects"
    store.mkdir(parents=True)
    (store / "keep.jsonl").write_text("{}")
    fs = RemoteTranscriptFilesystem(_launch_target())
    with pytest.raises(TranscriptUnavailableError, match="non-empty"):
        ensure_symlink_shared(store, tmp_path / "shared", fs=fs)
    # Fail-before-destroy: refused before any destructive rmdir/symlink call.
    op_names = [name for name, _ in fake_remote.calls]
    assert "rmdir" not in op_names
    assert "symlink" not in op_names


def test_remote_symlink_shared_end_to_end_makes_thread_visible(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    shared = tmp_path / "shared"
    (shared / "-repo-app").mkdir(parents=True)
    (shared / "-repo-app" / f"{TID}.jsonl").write_text("{}")
    target = tmp_path / "target"
    fs = RemoteTranscriptFilesystem(_launch_target())
    ensure_thread_available(
        _plugin("claude_code"),
        _session("claude_code"),
        current_config_dir=str(tmp_path / "current"),
        target_config_dir=str(target),
        policy="symlink_shared",
        shared_transcript_dir=str(shared),
        native_thread_store="projects",
        fs=fs,
    )
    assert (target / "projects").is_symlink()
    op_names = [name for name, _ in fake_remote.calls]
    assert "glob" in op_names  # discovery + re-check both ran remotely


# ── copy_thread_on_switch (remote) ──────────────────────────────────────────


def test_remote_copy_thread_on_switch_copies_codex_rollout(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    current = tmp_path / "current"
    target = tmp_path / "target"
    src = _write_codex_rollout(current)
    fs = RemoteTranscriptFilesystem(_launch_target())
    ensure_thread_available(
        _plugin("codex"),
        _session("codex"),
        current_config_dir=str(current),
        target_config_dir=str(target),
        policy="copy_thread_on_switch",
        shared_transcript_dir=None,
        native_thread_store="sessions",
        fs=fs,
    )
    dest = target / src.relative_to(current)
    assert dest.is_file()
    assert oct(dest.stat().st_mode)[-3:] == "600"
    op_names = [name for name, _ in fake_remote.calls]
    assert "copy_file" in op_names
    assert "mkdir" in op_names
    assert "glob" in op_names


def test_remote_copy_thread_on_switch_takes_the_thread_a_fork_continues(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    current = tmp_path / "current"
    target = tmp_path / "target"
    parent_id = "22222222-2222-2222-2222-222222222222"
    day = current / "sessions" / "2026" / "07" / "08"
    day.mkdir(parents=True)
    parent = day / f"rollout-2026-07-08T00-00-00-{parent_id}.jsonl"
    parent.write_text('{"type": "session_meta", "payload": {}}\n')
    base = {"thread_id": parent_id, "end_byte_offset": parent.stat().st_size}
    fork = day / f"rollout-2026-07-08T00-00-01-{TID}.jsonl"
    fork.write_text(json.dumps({"payload": {"history_base": base}}) + "\n")

    ensure_thread_available(
        _plugin("codex"),
        _session("codex"),
        current_config_dir=str(current),
        target_config_dir=str(target),
        policy="copy_thread_on_switch",
        shared_transcript_dir=None,
        native_thread_store="sessions",
        fs=RemoteTranscriptFilesystem(_launch_target()),
    )

    for source in (parent, fork):
        copy = target / source.relative_to(current)
        assert copy.read_bytes() == source.read_bytes()
    op_names = [name for name, _ in fake_remote.calls]
    assert "read_range" in op_names
    # A file's length is asked for, not read.
    assert "size" in op_names


def test_remote_copy_that_fails_part_way_leaves_the_file_as_it_was(
    tmp_path: Path, fake_remote: _FakeRemote, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, held = tmp_path / "source", tmp_path / "held"
    source.write_bytes(b"new, longer")
    held.write_bytes(b"old")

    def half_a_copy(src: str, dst: str) -> None:
        Path(dst).write_bytes(b"ne")
        raise OSError("no space left")

    monkeypatch.setattr(script_mod.shutil, "copy2", half_a_copy)

    with pytest.raises(TranscriptUnavailableError, match="no space left"):
        RemoteTranscriptFilesystem(_launch_target()).copy_file(
            str(source), str(held), 0o600, len(b"old")
        )

    assert held.read_bytes() == b"old"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["held", "source"]


@pytest.mark.parametrize("held", [None, "{"])
def test_remote_copy_leaves_a_target_written_since_it_was_chosen(
    tmp_path: Path,
    fake_remote: _FakeRemote,
    monkeypatch: pytest.MonkeyPatch,
    held: str | None,
) -> None:
    current, target = tmp_path / "current", tmp_path / "target"
    source = _write_codex_rollout(current)
    dest = target / source.relative_to(current)
    if held is not None:
        dest.parent.mkdir(parents=True)
        dest.write_text(held)
    copy2 = script_mod.shutil.copy2

    def another_writes_meanwhile(src: str, staged: str) -> None:
        copy2(src, staged)
        dest.write_text("written by another")

    monkeypatch.setattr(script_mod.shutil, "copy2", another_writes_meanwhile)

    with pytest.raises(TranscriptUnavailableError, match="changed while"):
        ensure_thread_available(
            _plugin("codex"),
            _session("codex"),
            current_config_dir=str(current),
            target_config_dir=str(target),
            policy="copy_thread_on_switch",
            shared_transcript_dir=None,
            native_thread_store="sessions",
            fs=RemoteTranscriptFilesystem(_launch_target()),
        )

    assert dest.read_text() == "written by another"
    assert [path.name for path in dest.parent.iterdir()] == [dest.name]


def test_remote_copy_replaces_nothing_once_its_time_limit_has_passed(
    tmp_path: Path, fake_remote: _FakeRemote, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, held = tmp_path / "source", tmp_path / "held"
    source.write_bytes(b"new, longer")
    held.write_bytes(b"old")
    copy2 = script_mod.shutil.copy2

    def slow_copy(src: str, staged: str) -> None:
        copy2(src, staged)
        time.sleep(0.1)

    monkeypatch.setattr(script_mod.shutil, "copy2", slow_copy)

    with pytest.raises(TranscriptUnavailableError, match="within the time limit"):
        RemoteTranscriptFilesystem(_launch_target(), timeout_seconds=0.1).copy_file(
            str(source), str(held), 0o600, len(b"old")
        )

    assert held.read_bytes() == b"old"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["held", "source"]


def test_remote_size_tells_a_missing_file_from_a_host_that_does_not_answer(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    fs = RemoteTranscriptFilesystem(_launch_target())
    held = tmp_path / "held"
    held.write_bytes(b"1234")

    assert fs.size(str(held)) == 4
    assert fs.size(str(tmp_path / "absent")) is None
    fake_remote.force_error("size", "ssh: connection reset")
    with pytest.raises(TranscriptUnavailableError, match="connection reset"):
        fs.size(str(held))


def test_remote_first_line_is_read_without_the_rest_and_the_rest_in_one(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    path = tmp_path / "rollout"
    path.write_bytes(b"first\n" + b"x" * (1024 * 1024))

    fs = RemoteTranscriptFilesystem(_launch_target())

    def reads() -> list[tuple[str, ...]]:
        return [args for op, args in fake_remote.calls if op == "read_range"]

    assert next(fs.lines(str(path))) == b"first\n"
    [args] = reads()
    assert int(args[-1]) <= 64 * 1024

    fake_remote.calls.clear()
    assert sum(map(len, fs.lines(str(path)))) == path.stat().st_size
    # The start, what is left, and the empty read that ends it.
    assert len(reads()) == 3


def _own_thread(config_dir: Path, agent: str, *said: str) -> Path:
    store = (
        "sessions/2026/07/08/rollout-2026-07-08T00-00-00-"
        if agent == "codex"
        else "projects/-repo-app/"
    )
    path = config_dir / f"{store}{TID}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps({"said": s}) + "\n" for s in said))
    return path


def _remote_move(agent: str, current: Path, target: Path) -> ThreadAvailability:
    return ensure_thread_available(
        _plugin(agent),
        _session(agent),
        current_config_dir=str(current),
        target_config_dir=str(target),
        policy="copy_thread_on_switch",
        shared_transcript_dir=None,
        native_thread_store=None,
        fs=RemoteTranscriptFilesystem(_launch_target()),
    )


@pytest.mark.parametrize("agent", ["claude_code", "codex"])
def test_remote_switch_there_and_back_takes_what_was_said_meanwhile(
    tmp_path: Path, fake_remote: _FakeRemote, agent: str
) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    first = _own_thread(a, agent, "one", "x" * 20_000)
    second = b / first.relative_to(a)
    _remote_move(agent, a, b)

    fake_remote.calls.clear()
    assert _remote_move(agent, a, b) == ThreadAvailability.PERSISTED
    # Copies of one length are told apart by their ends, not by reading them.
    reads = [args for op, args in fake_remote.calls if op == "read_range"]
    assert all(int(args[-1]) <= 64 * 1024 for args in reads)
    assert "copy_file" not in [op for op, _ in fake_remote.calls]

    with second.open("a") as handle:
        handle.write('{"said": "said in b"}\n')
    assert _remote_move(agent, b, a) == ThreadAvailability.PERSISTED
    assert first.read_bytes() == second.read_bytes()


@pytest.mark.parametrize("agent", ["claude_code", "codex"])
def test_remote_switch_never_overwrites_after_a_call_that_failed(
    tmp_path: Path,
    fake_remote: _FakeRemote,
    monkeypatch: pytest.MonkeyPatch,
    agent: str,
) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    _own_thread(a, agent, "one", "two")
    other = _own_thread(b, agent, "elsewhere")
    before = other.read_bytes()
    run = RemoteTranscriptFilesystem._run
    calls = failing = 0

    def flaky(fs: RemoteTranscriptFilesystem, op: str, *args: str) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return {"error": "gone"} if calls == failing else run(fs, op, *args)

    monkeypatch.setattr(RemoteTranscriptFilesystem, "_run", flaky)
    # Each call of the switch fails in turn, until none is left to fail.
    while calls >= failing:
        calls, failing = 0, failing + 1
        with pytest.raises(TranscriptUnavailableError):
            _remote_move(agent, a, b)
        assert other.read_bytes() == before
    assert failing > 2


@pytest.mark.parametrize("agent", ["claude_code", "codex"])
def test_remote_switch_refuses_when_no_read_answers(
    tmp_path: Path,
    fake_remote: _FakeRemote,
    monkeypatch: pytest.MonkeyPatch,
    agent: str,
) -> None:
    # A longer copy is told apart by reading: two failed reads are not alike.
    a, b = tmp_path / "a", tmp_path / "b"
    _own_thread(a, agent, "one", "two")
    other = _own_thread(b, agent, "one", "owt", "three")
    before = other.read_bytes()
    monkeypatch.setattr(RemoteTranscriptFilesystem, "read_range", lambda *_: None)

    with pytest.raises(TranscriptUnavailableError, match="cannot read"):
        _remote_move(agent, a, b)

    assert other.read_bytes() == before


def test_an_earlier_thread_the_host_cannot_be_asked_for_is_not_reported_missing(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    day = tmp_path / "sessions" / "2026" / "07" / "08"
    day.mkdir(parents=True)
    fork = day / f"rollout-2026-07-08T00-00-01-{TID}.jsonl"
    base = {
        "thread_id": "22222222-2222-2222-2222-222222222222",
        "end_byte_offset": 1,
    }
    fork.write_text(json.dumps({"payload": {"history_base": base}}) + "\n")
    plugin = _plugin("codex")
    assert isinstance(plugin, ContinuedTranscripts)
    fake_remote.force_error("glob", "ssh: connection reset")

    with pytest.raises(TranscriptUnavailableError, match="connection reset"):
        plugin.earlier_transcripts(
            _session("codex"),
            str(fork),
            str(tmp_path),
            RemoteTranscriptFilesystem(_launch_target()),
        )


@pytest.mark.parametrize("agent", ["claude_code", "codex"])
def test_remote_switch_refuses_when_the_thread_cannot_be_looked_for(
    tmp_path: Path, fake_remote: _FakeRemote, agent: str
) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    _own_thread(a, agent, "one", "two")
    stale = _own_thread(b, agent, "one")
    before = stale.read_bytes()
    fake_remote.force_error("glob", "ssh: connection reset")

    with pytest.raises(TranscriptUnavailableError, match="connection reset"):
        _remote_move(agent, a, b)

    assert stale.read_bytes() == before


def test_remote_copy_thread_on_switch_reports_unpersisted_source(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    fs = RemoteTranscriptFilesystem(_launch_target())
    result = ensure_thread_available(
        _plugin("codex"),
        _session("codex"),
        current_config_dir=str(tmp_path / "current"),
        target_config_dir=str(tmp_path / "target"),
        policy="copy_thread_on_switch",
        shared_transcript_dir=None,
        native_thread_store="sessions",
        fs=fs,
    )
    assert result == ThreadAvailability.UNPERSISTED
    # No copy/mkdir is attempted when there is no source artifact.
    op_names = [name for name, _ in fake_remote.calls]
    assert "copy_file" not in op_names
    assert "mkdir" not in op_names


def test_remote_copy_thread_on_switch_stops_before_copy_when_mkdir_fails(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    current = tmp_path / "current"
    target = tmp_path / "target"
    _write_codex_rollout(current)
    fs = RemoteTranscriptFilesystem(_launch_target())
    fake_remote.force_error("mkdir", "permission denied")
    with pytest.raises(TranscriptUnavailableError, match="permission denied"):
        ensure_thread_available(
            _plugin("codex"),
            _session("codex"),
            current_config_dir=str(current),
            target_config_dir=str(target),
            policy="copy_thread_on_switch",
            shared_transcript_dir=None,
            native_thread_store="sessions",
            fs=fs,
        )
    # Fail-before-destroy: the failed mkdir stops the copy before it starts,
    # and nothing was written under the target.
    op_names = [name for name, _ in fake_remote.calls]
    assert "copy_file" not in op_names
    assert not target.exists()


# ── transport-failure degradation ───────────────────────────────────────────


def test_remote_glob_artifacts_degrades_to_empty_on_transport_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A read-only query op failing at the transport layer (not the remote
    # logic) must degrade to "not found", not raise — fail-before-destroy
    # relies on this feeding into the policy's own TranscriptUnavailableError
    # rather than crashing with an unrelated exception.
    monkeypatch.setattr(
        SshLaunchTargetConfig,
        "build_remote_exec_args",
        lambda self, command, *a, **kw: ("ssh", "test-host", "python3 -"),
    )
    monkeypatch.setattr(
        remote_mod.subprocess,
        "run",
        lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired("ssh", 20)),
    )
    fs = RemoteTranscriptFilesystem(_launch_target())
    with pytest.raises(TranscriptUnavailableError, match="require_existing"):
        ensure_thread_available(
            _plugin("claude_code"),
            _session("claude_code"),
            current_config_dir=str(tmp_path / "current"),
            target_config_dir=str(tmp_path / "target"),
            policy="require_existing",
            shared_transcript_dir=None,
            native_thread_store="projects",
            fs=fs,
        )


def test_remote_probe_dir_tells_unreachable_from_missing(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    fs = RemoteTranscriptFilesystem(_launch_target())
    assert fs.probe_dir(str(tmp_path)) is True
    assert fs.probe_dir(str(tmp_path / "gone")) is False
    fake_remote.force_error("is_dir", "transport failure")
    assert fs.probe_dir(str(tmp_path)) is None


def test_remote_glob_stat_tells_unreachable_from_no_match(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    fs = RemoteTranscriptFilesystem(_launch_target())
    assert fs.glob_stat(str(tmp_path), "*.jsonl") == []
    fake_remote.force_error("glob_stat", "transport failure")
    assert fs.glob_stat(str(tmp_path), "*.jsonl") is None


def test_remote_glob_stat_gives_each_matchs_size_and_mtime(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    (tmp_path / "b.jsonl").write_bytes(b"12345")
    (tmp_path / "a.jsonl").write_bytes(b"")
    (tmp_path / "gone.jsonl").symlink_to(tmp_path / "missing")
    (tmp_path / "other.txt").write_bytes(b"x")
    fs = RemoteTranscriptFilesystem(_launch_target())

    found = fs.glob_stat(str(tmp_path), "*.jsonl")

    assert found is not None
    assert [(f.path, f.size, f.mtime_ns) for f in found] == [
        (str(tmp_path / name), size, (tmp_path / name).stat().st_mtime_ns)
        for name, size in (("a.jsonl", 0), ("b.jsonl", 5))
    ]


def test_remote_expanduser_resolves_against_remote_home(
    tmp_path: Path, fake_remote: _FakeRemote, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ``~`` must resolve against the remote home (here tmp_path stands in), not
    # the backend host, so downstream relative_to / symlink comparison see the
    # same absolute form the glob/symlink ops produce. Absolute paths skip the
    # round-trip entirely.
    monkeypatch.setenv("HOME", str(tmp_path))
    fs = RemoteTranscriptFilesystem(_launch_target())
    assert fs.expanduser("~/.codex-work") == str(tmp_path / ".codex-work")
    assert fs.expanduser("/abs/path") == "/abs/path"
    assert ("expanduser", ("/abs/path",)) not in fake_remote.calls
    assert ("expanduser", ("~/.codex-work",)) in fake_remote.calls


def test_remote_copy_thread_on_switch_with_tilde_config_dir(
    tmp_path: Path, fake_remote: _FakeRemote, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Regression: a ~-relative remote config_dir under copy_thread_on_switch
    # (codex's default) must not crash on relative_to — expanduser resolves the
    # base to the same absolute form glob returns.
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_codex_rollout(tmp_path / "cur")
    ensure_thread_available(
        _plugin("codex"),
        _session("codex"),
        current_config_dir="~/cur",
        target_config_dir="~/tgt",
        policy="copy_thread_on_switch",
        shared_transcript_dir=None,
        native_thread_store="sessions",
        fs=RemoteTranscriptFilesystem(_launch_target()),
    )
    assert (tmp_path / "tgt" / "sessions").is_dir()


def test_remote_symlink_shared_tilde_dir_matches_existing_symlink(
    tmp_path: Path, fake_remote: _FakeRemote, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Regression: with a ~-relative shared_transcript_dir and a pre-existing
    # symlink already pointing at the (absolute) shared dir, the idempotency
    # check must see them as equal — not raise the misleading "symlink to … not
    # the configured shared_transcript_dir". The thread isn't in shared here, so
    # the flow returns UNPERSISTED, proving the comparison passed rather than
    # tripping the mismatch.
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "shared").mkdir()
    store = tmp_path / "target" / "projects"
    store.parent.mkdir(parents=True)
    store.symlink_to(tmp_path / "shared", target_is_directory=True)
    fs = RemoteTranscriptFilesystem(_launch_target())
    result = ensure_thread_available(
        _plugin("claude_code"),
        _session("claude_code"),
        current_config_dir="~/current",
        target_config_dir=str(tmp_path / "target"),
        policy="symlink_shared",
        shared_transcript_dir="~/shared",
        native_thread_store="projects",
        fs=fs,
    )
    assert result == ThreadAvailability.UNPERSISTED


# ── read_range ──────────────────────────────────────────────────────────────


def test_remote_read_range_reads_bytes_and_reports_identity(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    target = tmp_path / f"{TID}.jsonl"
    target.write_bytes(b"line one\nline two\n")
    fs = RemoteTranscriptFilesystem(_launch_target())
    read = fs.read_range(str(target), 0, 256 * 1024)
    assert isinstance(read, RemoteRead)
    assert read.data == b"line one\nline two\n"
    assert read.size == 18
    st = target.stat()
    assert read.device == st.st_dev
    assert read.inode == st.st_ino


def test_remote_read_range_honors_offset(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    target = tmp_path / "t.jsonl"
    target.write_bytes(b"0123456789")
    fs = RemoteTranscriptFilesystem(_launch_target())
    read = fs.read_range(str(target), 4, 256 * 1024)
    assert isinstance(read, RemoteRead)
    assert read.data == b"456789"
    assert read.size == 10


def test_remote_read_range_caps_to_limit(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    target = tmp_path / "t.jsonl"
    target.write_bytes(b"0123456789")
    fs = RemoteTranscriptFilesystem(_launch_target())
    read = fs.read_range(str(target), 0, 4)
    assert isinstance(read, RemoteRead)
    assert read.data == b"0123"
    # size still reflects the whole file, not the capped read
    assert read.size == 10


def test_remote_read_range_metadata_only_with_zero_limit(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    target = tmp_path / "t.jsonl"
    target.write_bytes(b"0123456789")
    fs = RemoteTranscriptFilesystem(_launch_target())
    read = fs.read_range(str(target), 0, 0)
    assert isinstance(read, RemoteRead)
    assert read.data == b""
    assert read.size == 10


def test_remote_read_range_reports_the_modification_time(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    target = tmp_path / "t.jsonl"
    target.write_bytes(b"0123456789")
    fs = RemoteTranscriptFilesystem(_launch_target())
    read = fs.read_range(str(target), 0, 0)
    assert isinstance(read, RemoteRead)
    assert read.mtime_ns == target.stat().st_mtime_ns


def test_remote_read_range_offset_past_eof_returns_empty(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    target = tmp_path / "t.jsonl"
    target.write_bytes(b"0123456789")
    fs = RemoteTranscriptFilesystem(_launch_target())
    read = fs.read_range(str(target), 50, 256 * 1024)
    assert isinstance(read, RemoteRead)
    assert read.data == b""
    assert read.size == 10


def test_remote_read_range_binary_round_trip(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    target = tmp_path / "t.jsonl"
    payload = bytes(range(256))
    target.write_bytes(payload)
    fs = RemoteTranscriptFilesystem(_launch_target())
    read = fs.read_range(str(target), 0, 256 * 1024)
    assert isinstance(read, RemoteRead)
    assert read.data == payload


def test_remote_read_range_reports_a_missing_file(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    fs = RemoteTranscriptFilesystem(_launch_target())
    read = fs.read_range(str(tmp_path / "nope.jsonl"), 0, 256 * 1024)
    assert read == RemoteMissing()


def test_remote_read_range_directory_returns_none(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    fs = RemoteTranscriptFilesystem(_launch_target())
    assert fs.read_range(str(tmp_path), 0, 256 * 1024) is None


def test_remote_read_range_malformed_response_returns_none(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    target = tmp_path / "t.jsonl"
    target.write_bytes(b"data")
    fake_remote.force_error("read_range", "boom")
    fs = RemoteTranscriptFilesystem(_launch_target())
    assert fs.read_range(str(target), 0, 256 * 1024) is None


def test_remote_read_range_transport_failure_returns_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        SshLaunchTargetConfig,
        "build_remote_exec_args",
        lambda self, command, *a, **kw: ("ssh", "test-host", "python3 -"),
    )
    monkeypatch.setattr(
        remote_mod.subprocess,
        "run",
        lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired("ssh", 20)),
    )
    fs = RemoteTranscriptFilesystem(_launch_target())
    assert fs.read_range("/whatever", 0, 256 * 1024) is None


def test_remote_read_range_expands_tilde(
    tmp_path: Path, fake_remote: _FakeRemote, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "t.jsonl").write_bytes(b"hi")
    fs = RemoteTranscriptFilesystem(_launch_target())
    read = fs.read_range("~/t.jsonl", 0, 256 * 1024)
    assert isinstance(read, RemoteRead)
    assert read.data == b"hi"


def test_remote_script_ops_expand_tilde_against_the_running_host() -> None:
    # Ops resolve ``~`` on the host that runs the script (the remote one in
    # production; here the test host stands in), so a ``~``-relative config_dir
    # reaches the right directory.
    import json
    import os

    payload = _dispatch_script("exists", (os.path.expanduser("~"),))
    line = payload.decode().split(script_mod.SENTINEL, 1)[1]
    assert json.loads(line) == {"exists": True}
    # A bare ``~`` must resolve the same way, not stat a literal "~" entry.
    payload_tilde = _dispatch_script("exists", ("~",))
    line_tilde = payload_tilde.decode().split(script_mod.SENTINEL, 1)[1]
    assert json.loads(line_tilde) == {"exists": True}


# ── cutting a fork's copy ─────────────────────────────────────────────


def test_remote_copy_range_rechains_on_the_host_and_names_a_new_format(
    tmp_path: Path, fake_remote: _FakeRemote, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Lines are longer than a read, so they are joined across them.
    monkeypatch.setattr(remote_mod, "_LINES_FIRST_BYTES", 8)
    monkeypatch.setattr(remote_mod, "_LINES_CHUNK_BYTES", 8)
    source, copy = tmp_path / "source.jsonl", tmp_path / "copy.jsonl"
    before = b'{"type":"user","uuid":"a","parentUuid":null}\n'
    source.write_bytes(before + b'{"type":"user","uuid":"b","parentUuid":"a"}\n')
    fs = RemoteTranscriptFilesystem(_launch_target())

    fs.copy_range(str(source), str(copy), len(before), -1)

    assert json.loads(copy.read_bytes()) == {
        "type": "user",
        "uuid": "b",
        "parentUuid": None,
    }
    assert list(fs.lines(str(copy))) == copy.read_bytes().splitlines(keepends=True)

    source.write_bytes(before + b'{"type":"user","uuid":"b"}\n')
    with pytest.raises(TranscriptFormatError):
        fs.copy_range(str(source), str(tmp_path / "other.jsonl"), len(before), -1)
    assert not (tmp_path / "other.jsonl").exists()


def test_remote_last_compaction_reads_the_transcript_on_the_host(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    transcript = tmp_path / "transcript.jsonl"
    record = {
        "type": "system",
        "subtype": "compact_boundary",
        "timestamp": "2026-12-30T10:00:00.000Z",
    }
    transcript.write_text(json.dumps(record) + "\n")
    fs = RemoteTranscriptFilesystem(_launch_target())

    assert fs.last_compaction(str(transcript)) == "2026-12-30T10:00:00.000Z"
    transcript.write_text('{"type":"user"}\n')
    assert fs.last_compaction(str(transcript)) is None
    # A transcript the host cannot read is not one without a compaction.
    with pytest.raises(TranscriptUnavailableError):
        fs.last_compaction(str(tmp_path / "none.jsonl"))


def test_remote_last_compacted_reads_back_from_the_rollouts_end(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    rollout = tmp_path / "rollout.jsonl"
    records = [
        {"type": "compacted", "payload": {"message": "first"}},
        {"type": "compacted", "payload": {"message": "second"}},
        {"type": "response_item", "payload": {"text": 'a "compacted" word'}},
    ]
    rollout.write_text("".join(json.dumps(record) + "\n" for record in records))
    fs = RemoteTranscriptFilesystem(_launch_target())

    assert fs.last_compacted(str(rollout)) == {"message": "second"}
    first = len(json.dumps(records[0])) + 1
    assert fs.last_compacted(str(rollout), first) == {"message": "first"}
    # A record split across chunks is read whole.
    assert script_mod.last_compacted(str(rollout), chunk_bytes=8) == {
        "message": "second"
    }
    rollout.write_text('{"type":"response_item"}\n')
    assert fs.last_compacted(str(rollout)) is None
    with pytest.raises(TranscriptUnavailableError):
        fs.last_compacted(str(tmp_path / "none.jsonl"))


@pytest.mark.asyncio
async def test_a_claude_fork_over_ssh_copies_beside_the_source_on_the_host(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    project = tmp_path / "config" / "projects" / "-repo-app"
    project.mkdir(parents=True)
    records = [
        b'{"type":"user","uuid":"a","parentUuid":null}\n',
        b'{"type":"assistant","uuid":"b","parentUuid":"a"}\n',
        b'{"type":"user","uuid":"c","parentUuid":"b"}\n',
    ]
    source = project / f"{TID}.jsonl"
    source.write_bytes(b"".join(records))
    session, runtime = _remote_fork(tmp_path)

    async def copy(thread_id: str, cut: forking.ClaudeCut) -> bytes:
        made = await forking.write_cut(
            runtime, session, _plugin("claude_code"), thread_id, cut
        )
        assert made.path == str(project / f"{thread_id}.jsonl")
        data = Path(made.path).read_bytes()
        made.remove()
        assert not Path(made.path).exists()
        return data

    assert await copy("whole", forking.ClaudeCut(None)) == source.read_bytes()
    ends = len(records[0] + records[1])
    assert await copy("prefix", forking.ClaudeCut(ends)) == records[0] + records[1]
    # From a later byte, the first record it takes starts the chain.
    ranged = await copy("range", forking.ClaudeCut(None, ends))
    assert json.loads(ranged) == {"type": "user", "uuid": "c", "parentUuid": None}
    assert [op for op, _ in fake_remote.calls if op.startswith("copy")] == [
        "copy_prefix",
        "copy_prefix",
        "copy_range",
    ]
    # A record the running source is still writing is left out of a whole copy.
    with source.open("ab") as handle:
        handle.write(b'{"type":"assistant","uu')
    assert await copy("whole", forking.ClaudeCut(None)) == b"".join(records)


async def test_a_terminal_forks_whole_copy_over_ssh_ends_at_a_line(
    tmp_path: Path, fake_remote: _FakeRemote
) -> None:
    project = tmp_path / "config" / "projects" / "-repo-app"
    project.mkdir(parents=True)
    record = b'{"type":"user","uuid":"a","parentUuid":null}\n'
    (project / f"{TID}.jsonl").write_bytes(record + b'{"type":"assistant","uu')
    session, runtime = _remote_fork(tmp_path)

    copy = await forking.copy_for_fork(
        runtime, session, ClaudeTtyPlugin(), "new-thread", None
    )

    assert copy is not None and copy.path == str(project / "new-thread.jsonl")
    assert Path(copy.path).read_bytes() == record


def _hook_root(tmp_path: Path) -> Path:
    return tmp_path / ".waypoint" / ".waypoint-private" / "claude-hook" / "s1"


def test_remote_hook_folder_is_written_read_only_and_replaced(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _FakeRemote(monkeypatch)
    fs = RemoteTranscriptFilesystem(_launch_target())
    root = _hook_root(tmp_path)
    files = {"plugin/hooks/hooks.json": "{}", "requests/": ""}

    fs.replace_tree(str(root), "one", files)
    fs.replace_tree(str(root), "two", files)

    assert [p.name for p in root.iterdir()] == ["two"]
    hooks = root / "two" / "plugin" / "hooks"
    assert (hooks / "hooks.json").stat().st_mode & 0o777 == 0o400
    assert (root / "two" / "requests").stat().st_mode & 0o777 == 0o700

    fs.remove_tree(str(root))

    assert not root.exists()
    fs.remove_tree(str(root))


def test_remote_requests_are_listed_and_removed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _FakeRemote(monkeypatch)
    fs = RemoteTranscriptFilesystem(_launch_target())
    requests = tmp_path / "requests"
    requests.mkdir()
    (requests / "a.json").write_text("{}")
    (requests / "folder").mkdir()

    listing = fs.list_folder(str(requests))

    assert isinstance(listing, FolderListing)
    assert [(f.name, f.size) for f in listing.files] == [("a.json", 2)]
    fs.remove_files([str(requests / "a.json"), str(requests / "gone.json")])
    assert [p.name for p in requests.iterdir()] == ["folder"]
    assert isinstance(fs.list_folder(str(tmp_path / "none")), RemoteMissing)


def test_remote_trees_outside_waypoints_private_folder_are_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _FakeRemote(monkeypatch)
    fs = RemoteTranscriptFilesystem(_launch_target())
    kept = tmp_path / "kept"
    kept.mkdir()
    (kept / "file").write_text("x")
    escaping = _hook_root(tmp_path) / ".." / ".." / ".."

    for path in (str(kept), str(escaping / "kept")):
        with pytest.raises(TranscriptUnavailableError):
            fs.remove_tree(path)
        with pytest.raises(TranscriptUnavailableError):
            fs.replace_tree(path, "one", {"a": "b"})

    assert (kept / "file").read_text() == "x"


def test_remote_source_reads_a_whole_file_or_says_it_is_absent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _FakeRemote(monkeypatch)
    source = RemoteClaudeTranscriptByteSource(
        MagicMock(), "s1", TID, _launch_target(), None
    )
    path = tmp_path / "file"
    path.write_bytes(b"abc")

    assert source.read_whole(str(path), 3) == b"abc"
    assert source.read_whole(str(path), 2) is None
    assert source.read_whole(str(tmp_path / "none"), 3) is Absent.ABSENT
    listing = source.list_folder(str(tmp_path / "no-folder"))
    assert listing is not None and listing.files == []
    source.remove_files([str(path)])
    assert not path.exists()


# ── a claude_tty launch over SSH, with its approval hook ──


def _remote_hooks() -> Path:
    """Where the sessions' hooks sit under the remote home."""
    return Path.home() / ".waypoint" / ".waypoint-private" / "claude-hook"


def _ssh_session(state: dict[str, str]) -> SessionRecord:
    return _session("claude_code").model_copy(
        update={"launch_target_id": "remote-1", "transport_state": state}
    )


@pytest.fixture
def remote_cli(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, ...] | None]:
    """The version the SSH host's ``claude`` reports; set ``[0]`` to change it."""
    reported: list[tuple[int, ...] | None] = [(2, 1, 358)]
    monkeypatch.setattr(
        tty_plugin, "probe_remote_claude_cli_version", lambda *_: reported[0]
    )
    return reported


async def _ssh_launch(
    plugin: ClaudeTtyPlugin, runtime: MagicMock
) -> tuple[list[str], dict[str, str]]:
    return await pane_launch(
        plugin, runtime, launch_target=_launch_target(), cwd="/srv"
    )


async def test_an_ssh_launch_writes_its_hook_on_the_claude_host(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    remote_cli: list[tuple[int, ...] | None],
) -> None:
    _FakeRemote(monkeypatch)
    runtime = tty_runtime(tmp_path / "sessions", _launch_target())

    command, state = await _ssh_launch(ClaudeTtyPlugin(), runtime)

    folder = Path(state[HOOK_STATE_KEY])
    assert folder.parent == _remote_hooks() / "s1"
    assert command == ["--plugin-dir", str(folder / "plugin")]
    assert (folder / "plugin" / "hooks" / "hooks.json").exists()
    assert (folder / "requests").is_dir()
    assert not (tmp_path / "sessions").exists()


@pytest.mark.parametrize("version", [(2, 0, 9), None])
async def test_an_ssh_relaunch_without_the_hook_removes_the_earlier_folder(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    remote_cli: list[tuple[int, ...] | None],
    version: tuple[int, ...] | None,
) -> None:
    _FakeRemote(monkeypatch)
    plugin, runtime = ClaudeTtyPlugin(), tty_runtime(
        tmp_path / "sessions", _launch_target()
    )
    _, state = await _ssh_launch(plugin, runtime)
    (Path(state[HOOK_STATE_KEY]) / "requests" / "a.json").write_text("{}")

    remote_cli[0] = version
    command, state = await _ssh_launch(plugin, runtime)

    assert (command, state) == ([], {})
    assert not (_remote_hooks() / "s1").exists()


async def test_an_ssh_launch_goes_on_when_the_hook_cannot_be_written(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    remote_cli: list[tuple[int, ...] | None],
) -> None:
    remote = _FakeRemote(monkeypatch)
    remote.force_error("replace_tree", "No space left on device")

    command, state = await _ssh_launch(
        ClaudeTtyPlugin(), tty_runtime(tmp_path / "sessions", _launch_target())
    )

    assert (command, state) == ([], {})


@pytest.mark.parametrize("end", ["terminate", "delete"])
async def test_ending_an_ssh_session_removes_its_hook_from_the_host(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    remote_cli: list[tuple[int, ...] | None],
    end: str,
) -> None:
    _FakeRemote(monkeypatch)
    plugin, runtime = ClaudeTtyPlugin(), tty_runtime(
        tmp_path / "sessions", _launch_target()
    )
    plugin._tmux = MagicMock()
    plugin._tmux.terminate_session = AsyncMock()
    await _ssh_launch(plugin, runtime)
    # A later launch that recorded no hook leaves no name for the folder.
    session = _ssh_session({})

    if end == "terminate":
        await plugin.terminate_session(runtime, session)
    else:
        plugin.on_session_deleted(runtime, session)
        await asyncio.gather(*plugin._removals)

    assert not (_remote_hooks() / "s1").exists()
