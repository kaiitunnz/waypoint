"""Telling a Claude copy of a thread from a fork, a ``/clear`` and a byte copy, and
the host answers (lineage, copy lookup, the live process registry) behind it."""

import json
import os
import sys
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from waypoint.backends import transcript_fs_remote_script as script
from waypoint.backends.claude_code.threads import encode_project_dir
from waypoint.backends.claude_tty.byte_source import (
    LocalTranscriptByteSource,
    RemoteClaudeTranscriptByteSource,
)
from waypoint.backends.transcript_fs_remote import (
    CopyCandidate,
    RemoteTranscriptFilesystem,
    ThreadLineage,
)
from waypoint.launch_targets import SshLaunchTargetConfig

P = "11111111-1111-1111-1111-111111111111"
C = "22222222-2222-2222-2222-222222222222"
D = "33333333-3333-3333-3333-333333333333"
F = "44444444-4444-4444-4444-444444444444"
C2 = "55555555-5555-5555-5555-555555555555"
CWD = "/repo/app"


def _edges(*pairs: tuple[str, str]) -> list[dict[str, str]]:
    return [{"type": "claude_code_session", "id": i, "via": v} for i, v in pairs]


def _jsonl_bytes(*records: dict[str, Any]) -> bytes:
    return b"".join(json.dumps(r).encode() + b"\n" for r in records)


def _derived(owner: str, *pairs: tuple[str, str]) -> dict[str, Any]:
    return {
        "type": "derived-from",
        "v": 1,
        "sessionId": owner,
        "sessions": _edges(*pairs),
    }


def _copied(parent: str, count: int = 3) -> list[dict[str, Any]]:
    tag = {"sessionId": parent, "messageUuid": "m"}
    return [
        {"type": kind, "forkedFrom": tag, "message": {"content": f"{kind} {i}"}}
        for i in range(count)
        for kind in ("user", "assistant")
    ]


def _copy(
    child: str, parent: str, *, prefix_bytes: int = 0, **extra: Any
) -> list[dict[str, Any]]:
    """What an account Copy and a terminal ``/branch`` write: the owner, the
    copied records, then the lineage under the copy's own id, then its own."""
    padding = [
        {
            "type": "attachment",
            "forkedFrom": {"sessionId": parent},
            "blob": "x" * prefix_bytes,
        }
    ]
    ancestors = extra.get("ancestors", ())
    return [
        {"type": "session-owner", "sessionId": child},
        {"type": "api-request-route", "sessionId": child},
        *_copied(parent),
        *(padding if prefix_bytes else []),
        {"type": "atis-latch", "sessionId": child},
        _derived(child, *ancestors, (parent, "branch")),
        {"type": "session-owner", "sessionId": child},
        _derived(child, *ancestors, (parent, "branch"), (parent, "fork")),
        {"type": "user", "message": {"content": "own message"}},
    ]


def _native_fork(
    child: str,
    parent: str,
    tag_of: str,
    ancestors: tuple[tuple[str, str], ...] = (),
) -> list[dict[str, Any]]:
    # ``--fork-session``: tags keep the records' earlier owner, the lineage ends
    # with ``fork`` alone.
    return [
        {"type": "session-owner", "sessionId": child},
        _derived(child, *ancestors, (parent, "fork")),
        *_copied(tag_of),
        {"type": "user", "message": {"content": "own message"}},
    ]


def _write(
    path: Path, records: list[dict[str, Any]], mtime: float | None = None
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def _project(root: Path, name: str = "-repo-app") -> Path:
    return root / name


def _tree(tmp_path: Path) -> tuple[Path, float]:
    """A projects tree whose parent was last written an hour ago."""
    project = _project(tmp_path)
    now = time.time()
    _write(
        project / f"{P}.jsonl",
        [{"type": "user", "message": {"content": "hi"}}],
        now - 3600,
    )
    return project, now


def _successors(root: Path, parent: str = P) -> list[str]:
    return [
        c["id"] for c in script.find_copy_successors(str(root), "*/*.jsonl", parent)
    ]


# ── the criterion ────────────────────────────────────────────────────────────


def test_a_copy_is_found_with_its_lineage_far_into_the_file(tmp_path: Path) -> None:
    project, now = _tree(tmp_path)
    # The lineage sits well past the head the pre-filter reads.
    _write(project / f"{C}.jsonl", _copy(C, P, prefix_bytes=600 * 1024), now - 60)

    assert _successors(tmp_path) == [C]


def test_a_native_fork_of_the_parent_is_not_a_copy(tmp_path: Path) -> None:
    project, now = _tree(tmp_path)
    _write(project / f"{F}.jsonl", _native_fork(F, P, tag_of=P), now - 60)

    assert _successors(tmp_path) == []


def test_a_native_fork_of_a_copy_is_not_a_copy_of_the_original(tmp_path: Path) -> None:
    # Forks keep the copied records' tags, so F's head names P although F forks C.
    project, now = _tree(tmp_path)
    _write(project / f"{C}.jsonl", _copy(C, P), now - 120)
    ancestors = ((P, "branch"), (P, "fork"))
    _write(
        project / f"{F}.jsonl",
        _native_fork(F, C, tag_of=P, ancestors=ancestors),
        now - 60,
    )

    assert _successors(tmp_path) == [C]


def test_a_byte_copy_of_a_copy_is_not_a_copy(tmp_path: Path) -> None:
    # A Waypoint fork copies the file: its records keep the source's own id.
    project, now = _tree(tmp_path)
    _write(project / f"{C}.jsonl", _copy(C, P), now - 120)
    (project / f"{F}.jsonl").write_bytes((project / f"{C}.jsonl").read_bytes())
    os.utime(project / f"{F}.jsonl", (now - 60, now - 60))

    assert _successors(tmp_path) == [C]
    byte_copy = script.thread_lineage(str(tmp_path), "*/*.jsonl", F)
    assert byte_copy["copied"] and byte_copy["lineage"] is None


def test_a_clear_successor_is_not_a_copy(tmp_path: Path) -> None:
    project, now = _tree(tmp_path)
    _write(
        project / f"{C}.jsonl",
        [_derived(C, (P, "clear")), {"type": "user", "forkedFrom": {"sessionId": P}}],
        now - 60,
    )

    assert _successors(tmp_path) == []


def test_a_copy_of_a_copy_belongs_to_its_immediate_parent(tmp_path: Path) -> None:
    project, now = _tree(tmp_path)
    _write(project / f"{C}.jsonl", _copy(C, P), now - 120)
    _write(
        project / f"{D}.jsonl",
        _copy(D, C, ancestors=[(P, "branch"), (P, "fork")]),
        now - 60,
    )

    assert _successors(tmp_path, P) == [C]
    assert _successors(tmp_path, C) == [D]
    found = script.thread_lineage(str(tmp_path), "*/*.jsonl", D)
    assert found["copied"]
    lineage = found["lineage"]
    assert [entry[0] for entry in lineage] == [P, P, C, C]
    assert script.copy_parent(lineage) == C


def test_sibling_copies_come_newest_first(tmp_path: Path) -> None:
    project, now = _tree(tmp_path)
    _write(project / f"{C}.jsonl", _copy(C, P), now - 120)
    _write(project / f"{C2}.jsonl", _copy(C2, P), now - 30)

    assert _successors(tmp_path) == [C2, C]


def test_only_files_written_after_the_parent_in_its_folder_count(
    tmp_path: Path,
) -> None:
    project, now = _tree(tmp_path)
    _write(project / f"{C}.jsonl", _copy(C, P), now - 7200)  # older than the parent
    _write(_project(tmp_path, "-elsewhere") / f"{C2}.jsonl", _copy(C2, P), now - 30)

    assert _successors(tmp_path) == []


def test_an_ordinary_thread_is_not_copied_and_its_lineage_is_not_read(
    tmp_path: Path,
) -> None:
    project, now = _tree(tmp_path)
    _write(
        project / f"{C}.jsonl",
        [_derived(C, (P, "clear")), {"type": "user", "message": {"content": "hi"}}],
        now,
    )

    found = script.thread_lineage(str(tmp_path), "*/*.jsonl", C)

    assert found["copied"] is False and found["lineage"] is None


def test_the_head_says_whether_a_transcript_begins_with_copied_records() -> None:
    tagged = _jsonl_bytes(
        {"type": "session-owner"},
        {"type": "user", "forkedFrom": {"sessionId": P}},
    )
    ordinary = _jsonl_bytes({"type": "session-owner"}, {"type": "user"})
    metadata_only = _jsonl_bytes({"type": "session-owner"}, {"type": "mode"})
    cut_mid_record = ordinary.rsplit(b"\n", 2)[0] + b"\n" + b'{"type": "use'

    assert script.copied_head(tagged) is True
    assert script.copied_head(ordinary) is False
    assert script.copied_head(metadata_only) is None
    # A first record longer than the head leaves it unknown, not "not a copy".
    assert script.copied_head(cut_mid_record) is None
    # The last line may still be growing, so a record with no newline yet is not read.
    assert script.copied_head(b'{"type": "user"}') is None


def test_a_copy_whose_first_record_lies_past_the_head_still_has_its_lineage_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, now = _tree(tmp_path)
    big_first_prompt = {
        "type": "user",
        "message": {"content": "x" * 2000},
        "forkedFrom": {"sessionId": P},
    }
    _write(
        project / f"{C}.jsonl",
        [
            {"type": "session-owner", "sessionId": C},
            big_first_prompt,
            _derived(C, (P, "branch"), (P, "fork")),
        ],
        now - 60,
    )
    monkeypatch.setattr(script, "_COPY_HEAD_BYTES", 600)

    found = script.thread_lineage(str(tmp_path), "*/*.jsonl", C)

    assert found["copied"] is None
    assert script.copy_parent(found["lineage"]) == P


def test_an_unknown_parent_has_no_copies(tmp_path: Path) -> None:
    _write(_project(tmp_path) / f"{C}.jsonl", _copy(C, P), time.time())

    assert _successors(tmp_path) == []
    assert script.thread_lineage(str(tmp_path), "*/*.jsonl", P) is None


def test_the_lookups_tolerate_garbage_and_a_missing_root(tmp_path: Path) -> None:
    project, now = _tree(tmp_path)
    (project / f"{C}.jsonl").write_bytes(
        b'\x00not json\n[1]\n{"type": "derived-from"}\n'
    )
    os.utime(project / f"{C}.jsonl", (now, now))

    assert _successors(tmp_path) == []
    missing = str(tmp_path / "missing")
    assert script.find_copy_successors(missing, "*/*.jsonl", P) == []
    assert script.thread_lineage(missing, "*/*.jsonl", P) is None


def test_ops_emit_results(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project, now = _tree(tmp_path)
    _write(project / f"{C}.jsonl", _copy(C, P), now - 60)

    script.op_find_copy_successors(str(tmp_path), "*/*.jsonl", P)
    script.op_thread_lineage(str(tmp_path), "*/*.jsonl", C)
    script.op_thread_lineage(str(tmp_path), "*/*.jsonl", D)
    copies, lineage, absent = (
        json.loads(line.removeprefix(script.SENTINEL))
        for line in capsys.readouterr().out.splitlines()
    )
    assert [c["id"] for c in copies["copies"]] == [C]
    assert lineage["found"] and lineage["lineage"][-1] == [P, "fork"]
    assert absent == {"found": False}


# ── host answers ─────────────────────────────────────────────────────────────


def _local_source(config_dir: Path, thread: str = P) -> LocalTranscriptByteSource:
    return LocalTranscriptByteSource(CWD, thread, str(config_dir))


def _config_tree(config_dir: Path) -> tuple[Path, float]:
    project = config_dir / "projects" / encode_project_dir(CWD)
    now = time.time()
    _write(
        project / f"{P}.jsonl",
        [{"type": "user", "message": {"content": "hi"}}],
        now - 3600,
    )
    return project, now


def test_the_local_source_answers_lineage_and_copies(tmp_path: Path) -> None:
    project, now = _config_tree(tmp_path)
    _write(project / f"{C}.jsonl", _copy(C, P), now - 60)
    source = _local_source(tmp_path)

    (copy,) = source.find_copy_successors(P)
    assert copy.id == C and copy.mtime == pytest.approx(now - 60, abs=1)
    found = source.thread_lineage(C)
    assert isinstance(found, ThreadLineage) and found.lineage is not None
    assert found.lineage[-1] == (P, "fork")
    assert source.thread_lineage(D) is None
    assert source.find_copy_successors(D) == []


def test_the_local_source_keeps_a_head_that_shows_nothing_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, now = _config_tree(tmp_path)
    big_first_prompt = {
        "type": "user",
        "message": {"content": "x" * 2000},
        "forkedFrom": {"sessionId": P},
    }
    _write(
        project / f"{C}.jsonl",
        [big_first_prompt, _derived(C, (P, "branch"))],
        now - 60,
    )
    monkeypatch.setattr(script, "_COPY_HEAD_BYTES", 600)

    found = _local_source(tmp_path).thread_lineage(C)

    assert found is not None and found.copied is None
    assert found.lineage == ((P, "branch"),)


def test_the_registry_is_read_only_when_it_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    entry = sessions / "4242.json"
    entry.write_text(json.dumps({"pid": 4242, "sessionId": P}))
    source = _local_source(tmp_path)
    reads: list[Path] = []
    real = Path.read_bytes

    def counting(self: Path) -> bytes:
        reads.append(self)
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", counting)

    assert source.live_thread_id(4242, None) == P
    assert source.live_thread_id(4242, None) == P
    assert len(reads) == 1  # the second tick was one stat

    entry.write_text(json.dumps({"pid": 4242, "sessionId": C, "status": "busy"}))
    assert source.live_thread_id(4242, None) == C
    assert len(reads) == 2


def test_the_registry_answers_nothing_without_a_file_or_a_pid(tmp_path: Path) -> None:
    (tmp_path / "sessions").mkdir()
    source = _local_source(tmp_path)

    assert source.live_thread_id(None, None) is None
    assert source.live_thread_id(99, None) is None
    (tmp_path / "sessions" / "99.json").write_text("not json")
    assert source.live_thread_id(99, None) is None


def test_the_registry_follows_the_sessions_config_dir_not_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / ".claude" / "sessions").mkdir(parents=True)
    (home / ".claude" / "sessions" / "7.json").write_text(json.dumps({"sessionId": D}))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    profile = tmp_path / "profile"
    (profile / "sessions").mkdir(parents=True)
    (profile / "sessions" / "7.json").write_text(json.dumps({"sessionId": C}))

    assert _local_source(profile).live_thread_id(7, None) == C


def _remote_source(fs: MagicMock) -> RemoteClaudeTranscriptByteSource:
    target = SshLaunchTargetConfig(
        id="r", name="R", ssh_destination="h", ssh_bin="/bin/sh"
    )
    source = RemoteClaudeTranscriptByteSource(MagicMock(), "s1", P, target, "~/.claude")
    source._fs = fs
    source._resolved_config_root = MagicMock(return_value="~/.claude")  # type: ignore[method-assign]
    return source


def test_the_remote_source_delegates_and_has_no_live_answer() -> None:
    fs = MagicMock()
    fs.find_copy_successors.return_value = [CopyCandidate(C, 1.0)]
    fs.thread_lineage.return_value = ThreadLineage(2.0, True, ((P, "branch"),))
    source = _remote_source(fs)

    assert source.find_copy_successors(P) == [CopyCandidate(C, 1.0)]
    assert source.thread_lineage(C) == ThreadLineage(2.0, True, ((P, "branch"),))
    fs.find_copy_successors.assert_called_once_with(
        "~/.claude", "projects/*/*.jsonl", P
    )
    assert source.live_thread_id(123, None) is None


def test_the_remote_source_degrades_without_a_config_root() -> None:
    source = _remote_source(MagicMock())
    source._resolved_config_root = MagicMock(side_effect=RuntimeError("no home"))  # type: ignore[method-assign]

    assert source.find_copy_successors(P) == []
    assert source.thread_lineage(C) is None


def test_the_remote_fs_reads_the_script_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = SshLaunchTargetConfig(
        id="r", name="R", ssh_destination="h", ssh_bin="/bin/sh"
    )
    fs = RemoteTranscriptFilesystem(target)
    calls: list[tuple[str, ...]] = []
    replies: list[dict[str, Any]] = [
        {"copies": [{"id": C, "mtime": 5}, {"id": 7}, "x"]},
        {"error": "boom"},
        {
            "found": True,
            "path": "/p",
            "mtime": 9.5,
            "copied": True,
            "lineage": [[P, "branch"], [P, None]],
        },
        {"found": False},
        {"found": True, "path": "/p", "mtime": "bad", "lineage": []},
    ]

    def fake_run(op: str, *args: str) -> dict[str, Any]:
        calls.append((op, *args))
        return replies.pop(0)

    monkeypatch.setattr(fs, "_run", fake_run)
    pattern = "projects/*/*.jsonl"

    assert fs.find_copy_successors("~/.claude", pattern, P) == [CopyCandidate(C, 5.0)]
    assert fs.find_copy_successors("~/.claude", pattern, P) == []
    assert fs.thread_lineage("~/.claude", pattern, C) == ThreadLineage(
        9.5, True, ((P, "branch"), (P, ""))
    )
    assert fs.thread_lineage("~/.claude", pattern, C) is None
    assert fs.thread_lineage("~/.claude", pattern, C) is None
    assert calls[0] == ("find_copy_successors", "~/.claude", pattern, P)


def test_a_registry_file_for_another_pane_answers_nothing(tmp_path: Path) -> None:
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "5.json").write_text(
        json.dumps({"sessionId": C, "tmux": "claude_code-ab:@0.%3"})
    )

    assert _local_source(tmp_path).live_thread_id(5, "%7") is None
    assert _local_source(tmp_path).live_thread_id(5, "%3") == C
    assert _local_source(tmp_path).live_thread_id(5, None) == C


def test_a_registry_file_that_names_no_pane_answers_nothing_for_a_pane(
    tmp_path: Path,
) -> None:
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "5.json").write_text(json.dumps({"sessionId": C}))

    assert _local_source(tmp_path).live_thread_id(5, "%3") is None
    assert _local_source(tmp_path).live_thread_id(5, None) == C


def test_the_new_ops_are_dispatched_by_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project, now = _tree(tmp_path)
    _write(project / f"{C}.jsonl", _copy(C, P), now - 60)

    def run(*argv: str) -> dict[str, Any]:
        monkeypatch.setattr(sys, "argv", ["script", *argv])
        script.main()
        line = capsys.readouterr().out.strip()
        return json.loads(line.removeprefix(script.SENTINEL))

    copies = run("find_copy_successors", str(tmp_path), "*/*.jsonl", P)
    lineage = run("thread_lineage", str(tmp_path), "*/*.jsonl", C)

    assert [c["id"] for c in copies["copies"]] == [C]
    assert lineage["found"] and lineage["copied"]
