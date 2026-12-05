"""Telling a Claude copy of a thread from a fork, a ``/clear`` and a byte copy, and
the host answers (lineage, copy lookup, boundary, the live process registry) behind
it."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import IO, Any, Self
from unittest.mock import MagicMock

import pytest

from claude_tty_transcripts import (
    copied_turns,
    copy_records,
    derived,
    jsonl,
    prompt,
    write_jsonl,
)
from waypoint.backends import transcript_fs_remote as remote_mod
from waypoint.backends import transcript_fs_remote_script as script
from waypoint.backends.claude_code.thread_copies import (
    CopyCandidate,
    CopyWatch,
    Hop,
    ThreadLineage,
    copy_candidates_from,
    newest_copy_hops,
    process_hops,
    thread_lineage_from,
)
from waypoint.backends.claude_code.threads import encode_project_dir
from waypoint.backends.claude_tty.byte_source import (
    LocalTranscriptByteSource,
    RemoteClaudeTranscriptByteSource,
)
from waypoint.backends.transcript_fs_remote import RemoteTranscriptFilesystem
from waypoint.backends.transcripts import TranscriptUnavailableError
from waypoint.launch_targets import SshLaunchTargetConfig

P = "11111111-1111-1111-1111-111111111111"
C = "22222222-2222-2222-2222-222222222222"
D = "33333333-3333-3333-3333-333333333333"
F = "44444444-4444-4444-4444-444444444444"
C2 = "55555555-5555-5555-5555-555555555555"
CWD = "/repo/app"


class _CountedFile:
    """A file that counts the bytes read from it."""

    def __init__(self, fh: IO[bytes], counter: list[int]) -> None:
        self._fh, self._counter = fh, counter

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: Any) -> None:
        self._fh.close()

    def read(self, size: int = -1) -> bytes:
        data = self._fh.read(size)
        self._counter[0] += len(data)
        return data

    def seek(self, offset: int, whence: int = 0) -> int:
        return self._fh.seek(offset, whence)


@pytest.fixture
def bytes_read(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The bytes the script has read so far from the files it opens."""
    counter = [0]

    def counting_open(path: str, mode: str = "rb") -> _CountedFile:
        return _CountedFile(open(path, mode), counter)

    monkeypatch.setattr(script, "open", counting_open, raising=False)
    return counter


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
        derived(child, *ancestors, (parent, "fork")),
        *copied_turns(tag_of),
        prompt("own message"),
    ]


def _compacted(child: str, *pairs: tuple[str, str]) -> dict[str, Any]:
    """The lineage the CLI appends when ``child`` compacts: its edges and one to
    itself."""
    return derived(child, *pairs, (child, "compact"))


def _filler(count: int, size: int = 1000) -> list[dict[str, Any]]:
    return [prompt("x" * size) for _ in range(count)]


def _tree(root: Path) -> tuple[Path, float]:
    """A projects tree whose parent was last written an hour ago."""
    project = root / encode_project_dir(CWD)
    now = time.time()
    write_jsonl(project / f"{P}.jsonl", [prompt("hi")], now - 3600)
    return project, now


def _successors(root: Path, parent: str = P) -> list[str]:
    return [
        c["id"] for c in script.find_copy_successors(str(root), "*/*.jsonl", parent)
    ]


# ── the criterion ────────────────────────────────────────────────────────────


def test_a_copy_is_found_with_its_lineage_far_into_the_file(tmp_path: Path) -> None:
    project, now = _tree(tmp_path)
    # The lineage sits well past the head the pre-filter reads.
    write_jsonl(
        project / f"{C}.jsonl", copy_records(C, P, prefix_bytes=600 * 1024), now - 60
    )

    assert _successors(tmp_path) == [C]


def test_a_native_fork_of_the_parent_is_not_a_copy(tmp_path: Path) -> None:
    project, now = _tree(tmp_path)
    write_jsonl(project / f"{F}.jsonl", _native_fork(F, P, tag_of=P), now - 60)

    assert _successors(tmp_path) == []


def test_a_native_fork_of_a_copy_is_not_a_copy_of_the_original(tmp_path: Path) -> None:
    # Forks keep the copied records' tags, so F's head names P although F forks C.
    project, now = _tree(tmp_path)
    write_jsonl(project / f"{C}.jsonl", copy_records(C, P), now - 120)
    ancestors = ((P, "branch"), (P, "fork"))
    write_jsonl(
        project / f"{F}.jsonl",
        _native_fork(F, C, tag_of=P, ancestors=ancestors),
        now - 60,
    )

    assert _successors(tmp_path) == [C]


def test_a_byte_copy_of_a_copy_is_not_a_copy(tmp_path: Path) -> None:
    # A Waypoint fork copies the file: its records keep the source's own id.
    project, now = _tree(tmp_path)
    write_jsonl(project / f"{C}.jsonl", copy_records(C, P), now - 120)
    (project / f"{F}.jsonl").write_bytes((project / f"{C}.jsonl").read_bytes())
    os.utime(project / f"{F}.jsonl", (now - 60, now - 60))

    assert _successors(tmp_path) == [C]
    byte_copy = script.thread_lineage(str(tmp_path), "*/*.jsonl", F)
    assert byte_copy["copied"] and byte_copy["lineage"] is None


def test_a_clear_successor_is_not_a_copy(tmp_path: Path) -> None:
    project, now = _tree(tmp_path)
    write_jsonl(
        project / f"{C}.jsonl",
        [derived(C, (P, "clear")), {"type": "user", "forkedFrom": {"sessionId": P}}],
        now - 60,
    )

    assert _successors(tmp_path) == []


def test_a_copy_of_a_copy_belongs_to_its_immediate_parent(tmp_path: Path) -> None:
    project, now = _tree(tmp_path)
    write_jsonl(project / f"{C}.jsonl", copy_records(C, P), now - 120)
    write_jsonl(
        project / f"{D}.jsonl",
        copy_records(D, C, ancestors=[(P, "branch"), (P, "fork")]),
        now - 60,
    )

    assert _successors(tmp_path, P) == [C]
    assert _successors(tmp_path, C) == [D]
    found = script.thread_lineage(str(tmp_path), "*/*.jsonl", D)
    assert found["copied"]
    lineage = found["lineage"]
    assert [entry[0] for entry in lineage] == [P, P, C, C]
    assert script.copy_parent(lineage, D) == C


def test_every_sibling_copy_is_found(tmp_path: Path) -> None:
    project, now = _tree(tmp_path)
    write_jsonl(project / f"{C}.jsonl", copy_records(C, P), now - 120)
    write_jsonl(project / f"{C2}.jsonl", copy_records(C2, P), now - 30)

    assert sorted(_successors(tmp_path)) == sorted([C, C2])


def test_only_files_written_after_the_parent_in_its_folder_count(
    tmp_path: Path,
) -> None:
    project, now = _tree(tmp_path)
    # Older than the parent, and in another project folder.
    write_jsonl(project / f"{C}.jsonl", copy_records(C, P), now - 7200)
    write_jsonl(tmp_path / "-elsewhere" / f"{C2}.jsonl", copy_records(C2, P), now - 30)

    assert _successors(tmp_path) == []


def test_an_ordinary_thread_is_not_copied_and_its_lineage_is_not_read(
    tmp_path: Path,
) -> None:
    project, now = _tree(tmp_path)
    write_jsonl(project / f"{C}.jsonl", [derived(C, (P, "clear")), prompt("hi")], now)

    found = script.thread_lineage(str(tmp_path), "*/*.jsonl", C)

    assert found["copied"] is False and found["lineage"] is None


def test_the_head_says_whether_a_transcript_begins_with_copied_records() -> None:
    tagged = jsonl({"type": "session-owner"}, prompt("x", forkedFrom={"sessionId": P}))
    ordinary = jsonl({"type": "session-owner"}, {"type": "user"})
    metadata_only = jsonl({"type": "session-owner"}, {"type": "mode"})
    cut_mid_record = ordinary.rsplit(b"\n", 2)[0] + b"\n" + b'{"type": "use'

    assert script.copied_head(tagged) is True
    assert script.copied_head(ordinary) is False
    assert script.copied_head(metadata_only) is None
    # A first record longer than the head leaves it unknown, not "not a copy".
    assert script.copied_head(cut_mid_record) is None
    # The last line may still be growing, so a record with no newline yet is not read.
    assert script.copied_head(b'{"type": "user"}') is None


def test_an_unknown_parent_has_no_copies(tmp_path: Path) -> None:
    write_jsonl(
        tmp_path / encode_project_dir(CWD) / f"{C}.jsonl",
        copy_records(C, P),
        time.time(),
    )

    assert _successors(tmp_path) == []
    assert script.thread_lineage(str(tmp_path), "*/*.jsonl", P) == {"found": False}


def test_the_lookups_tolerate_garbage_and_a_missing_root(tmp_path: Path) -> None:
    project, now = _tree(tmp_path)
    (project / f"{C}.jsonl").write_bytes(
        b'\x00not json\n[1]\n{"type": "derived-from"}\n'
    )
    os.utime(project / f"{C}.jsonl", (now, now))

    assert _successors(tmp_path) == []
    missing = str(tmp_path / "missing")
    assert script.find_copy_successors(missing, "*/*.jsonl", P) == []
    assert script.thread_lineage(missing, "*/*.jsonl", P) == {"found": False}


# ── a copy that has compacted ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("lineage", "thread", "parent"),
    [
        ([[P, "branch"], [P, "fork"], [C, "compact"]], C, P),
        (
            [[P, "branch"], [P, "fork"], [C, "branch"], [C, "fork"], [D, "compact"]],
            D,
            C,
        ),
        (
            [[P, "branch"], [P, "fork"], [C, "compact"], [C, "branch"], [D, "compact"]],
            D,
            C,
        ),
        ([[C, "compact"]], C, None),
        ([[P, "fork"], [C, "compact"]], C, None),
        ([], C, None),
        (None, C, None),
    ],
    ids=[
        "a copy",
        "a copy of a copy",
        "a copy of a copy whose middle copy compacted",
        "only itself",
        "a fork",
        "no entries",
        "no lineage",
    ],
)
def test_a_copys_own_edges_do_not_hide_the_thread_it_copies(
    lineage: list[list[str]] | None, thread: str, parent: str | None
) -> None:
    assert script.copy_parent(lineage, thread) == parent


def test_a_copy_that_compacted_is_still_a_copy(tmp_path: Path) -> None:
    project, now = _tree(tmp_path)
    write_jsonl(
        project / f"{C}.jsonl",
        [*copy_records(C, P), _compacted(C, (P, "branch"), (P, "fork"))],
        now - 60,
    )

    assert _successors(tmp_path) == [C]
    found = script.thread_lineage(str(tmp_path), "*/*.jsonl", C)
    assert found["lineage"][-1] == [C, "compact"]
    assert script.copy_parent(found["lineage"], C) == P


def test_a_copy_of_a_copy_that_compacted_is_still_a_copy(tmp_path: Path) -> None:
    project, now = _tree(tmp_path)
    ancestors = [(P, "branch"), (P, "fork")]
    write_jsonl(project / f"{C}.jsonl", copy_records(C, P), now - 120)
    write_jsonl(
        project / f"{D}.jsonl",
        [
            *copy_records(D, C, ancestors=ancestors),
            _compacted(D, *ancestors, (C, "branch"), (C, "fork")),
        ],
        now - 60,
    )

    assert _successors(tmp_path, C) == [D]


# ── the lineage is read from the end ─────────────────────────────────────────


def test_a_copy_whose_lineage_sits_only_in_the_tail_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bytes_read: list[int]
) -> None:
    monkeypatch.setattr(script, "_LINEAGE_TAIL_BYTES", 8 * 1024)
    project, now = _tree(tmp_path)
    write_jsonl(
        project / f"{C}.jsonl", copy_records(C, P, prefix_bytes=300 * 1024), now - 60
    )

    assert _successors(tmp_path) == [C]
    # The head and the tail, not the 300 KiB between.
    assert bytes_read[0] <= script._HEAD_BYTES + 8 * 1024


def test_the_last_lineage_in_the_tail_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(script, "_LINEAGE_TAIL_BYTES", 4 * 1024)
    path = write_jsonl(
        tmp_path / f"{C}.jsonl",
        [
            *copy_records(C, P),
            *_filler(20),
            derived(C, (P, "branch")),
            *_filler(1),
            _compacted(C, (P, "branch"), (P, "fork")),
        ],
    )

    # No copied record comes before the first own one in the window, so the
    # boundary is not known from it.
    assert script.own_lineage(str(path), C) == (
        [[P, "branch"], [P, "fork"], [C, "compact"]],
        None,
    )


def _far_copy(project: Path, now: float) -> Path:
    """A copy that names itself first, as the CLI writes it, and whose own lineage
    lies 100 KiB in and well before the end."""
    return write_jsonl(
        project / f"{C}.jsonl",
        [*copy_records(C, P, prefix_bytes=100 * 1024), *_filler(300)],
        now - 60,
    )


def test_a_lineage_before_the_window_is_read_from_the_first_own_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bytes_read: list[int]
) -> None:
    window, chunk = 4 * 1024, 16 * 1024
    monkeypatch.setattr(script, "_LINEAGE_TAIL_BYTES", window)
    monkeypatch.setattr(script, "_BOUNDARY_CHUNK_BYTES", chunk)
    project, now = _tree(tmp_path)
    path = str(_far_copy(project, now))
    boundary = script.copy_boundary(path, C)
    bytes_read[0] = 0

    assert boundary is not None
    assert script.own_lineage(path, C) == ([[P, "branch"]], boundary)
    # The window, the head that names the copy, then the file up to the record.
    assert bytes_read[0] <= window + script._HEAD_BYTES + boundary + chunk
    assert script.thread_lineage(str(tmp_path), "*/*.jsonl", C) == {
        "found": True,
        "copied": True,
        "lineage": [[P, "branch"]],
        "boundary": boundary,
    }


def test_a_copy_whose_lineage_is_before_the_window_is_found_by_the_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(script, "_LINEAGE_TAIL_BYTES", 4 * 1024)
    project, now = _tree(tmp_path)
    _far_copy(project, now)

    assert _successors(tmp_path) == [C]


async def test_a_copy_whose_lineage_is_before_the_window_is_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(script, "_LINEAGE_TAIL_BYTES", 4 * 1024)
    project, now = _tree(tmp_path / "projects")
    _far_copy(project, now)
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "5.json").write_text(json.dumps({"sessionId": C}))
    source = _local_source(tmp_path)

    boundary = script.copy_boundary(str(project / f"{C}.jsonl"), C)
    hops = await process_hops(source, P, 5, None, CopyWatch(), lambda _: False)
    assert hops == [Hop(C, boundary)]
    assert await newest_copy_hops(source, P, lambda _: False) == [Hop(C, boundary)]


def test_a_byte_copy_of_a_copy_is_not_searched_for_a_record_of_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bytes_read: list[int]
) -> None:
    window = 4 * 1024
    monkeypatch.setattr(script, "_LINEAGE_TAIL_BYTES", window)
    project, now = _tree(tmp_path)
    # A Waypoint fork of C: its records name C and carry C's lineage, and none of it
    # is under the fork's own id.
    write_jsonl(
        project / f"{F}.jsonl",
        [*copy_records(C, P, prefix_bytes=300 * 1024), *_filler(30)],
        now - 60,
    )
    path = str(project / f"{F}.jsonl")
    bound = 2 * script._HEAD_BYTES + window

    assert _successors(tmp_path) == []
    assert bytes_read[0] <= bound
    bytes_read[0] = 0
    assert script.own_lineage(path, F) == (None, None)
    assert bytes_read[0] <= bound
    bytes_read[0] = 0
    found = script.thread_lineage(str(tmp_path), "*/*.jsonl", F)
    assert found["copied"] and found["lineage"] is None and found["boundary"] is None
    assert bytes_read[0] <= bound


def test_a_file_smaller_than_the_window_is_read_once(
    tmp_path: Path, bytes_read: list[int]
) -> None:
    path = write_jsonl(tmp_path / f"{C}.jsonl", [prompt("hi")])

    assert script.own_lineage(str(path), C) == (None, None)
    assert bytes_read[0] == path.stat().st_size


def test_a_file_with_no_own_record_has_no_lineage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(script, "_LINEAGE_TAIL_BYTES", 4 * 1024)
    path = write_jsonl(
        tmp_path / f"{C}.jsonl",
        [
            {"type": "session-owner", "sessionId": C},
            derived(F, (P, "branch")),
            *_filler(40),
        ],
    )

    assert script.own_lineage(str(path), C) == (None, None)


@pytest.mark.parametrize("sessions", ["none", []], ids=["not a list", "empty"])
def test_a_lineage_record_without_entries_keeps_the_one_before_it(
    tmp_path: Path, sessions: Any
) -> None:
    path = write_jsonl(
        tmp_path / f"{C}.jsonl",
        [
            derived(C, (P, "branch")),
            {"type": "derived-from", "sessionId": C, "sessions": sessions},
        ],
    )

    assert script.own_lineage(str(path), C) == ([[P, "branch"]], None)


def test_an_end_that_holds_copied_records_means_the_copy_has_written_no_lineage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bytes_read: list[int]
) -> None:
    searched: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        script, "_first_own_record", lambda *args: searched.append(args)
    )
    path = write_jsonl(
        tmp_path / f"{C}.jsonl",
        [{"type": "session-owner", "sessionId": C}, *copied_turns(P, count=6000)],
    )
    assert path.stat().st_size > script._LINEAGE_TAIL_BYTES

    assert script.own_lineage(str(path), C) == (None, None)

    assert searched == []
    # The last MiB once: the head that would name the copy is not read.
    assert bytes_read[0] == script._LINEAGE_TAIL_BYTES


def test_a_lineage_read_from_the_end_brings_the_boundary_after_the_copied_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(script, "_LINEAGE_TAIL_BYTES", 8 * 1024)
    first = derived(C, (P, "branch"))
    path = write_jsonl(
        tmp_path / f"{C}.jsonl",
        [
            *_filler(30),
            *copied_turns(P, count=2),
            first,
            derived(C, (P, "branch"), (P, "fork")),
            prompt("own message"),
        ],
    )
    boundary = script.copy_boundary(str(path), C)

    assert boundary is not None
    assert script.own_lineage(str(path), C) == ([[P, "branch"], [P, "fork"]], boundary)


def test_a_copy_found_in_its_head_comes_with_its_boundary(tmp_path: Path) -> None:
    project, now = _tree(tmp_path)
    path = str(write_jsonl(project / f"{C}.jsonl", copy_records(C, P), now - 60))
    boundary = script.copy_boundary(path, C)

    (found,) = script.find_copy_successors(str(tmp_path), "*/*.jsonl", P)

    assert boundary is not None
    assert (found["id"], found["boundary"]) == (C, boundary)
    lineage = script.thread_lineage(str(tmp_path), "*/*.jsonl", C)
    assert lineage["boundary"] == boundary


def test_a_window_that_starts_inside_a_line_does_not_read_that_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lineage = json.dumps(derived(C, (P, "branch"))).encode()
    filler = jsonl(*_filler(5, 100))
    whole = tmp_path / "whole.jsonl"
    whole.write_bytes(lineage + b"\n" + filler)
    # The window opens at a lineage record that is the tail end of a longer line.
    cut = tmp_path / "cut.jsonl"
    cut.write_bytes(b'{"junk": 1}' + lineage + b"\n" + filler)
    monkeypatch.setattr(script, "_LINEAGE_TAIL_BYTES", len(lineage) + 1 + len(filler))

    assert script.own_lineage(str(whole), C) == ([[P, "branch"]], None)
    assert script.own_lineage(str(cut), C) == (None, None)


# ── where a copy's own records start ─────────────────────────────────────────


def _copy_with_boundary() -> tuple[list[dict[str, Any]], int]:
    """A copy's records, and the offset just past its first own lineage record."""
    before = [
        {"type": "session-owner", "sessionId": C},
        # Other sessions' lineage, one of which names the copy.
        derived(F, (P, "branch")),
        derived(D, (C, "branch")),
        prompt(f"a message that mentions {C}"),
        *copied_turns(P),
        derived(C, (P, "branch")),
    ]
    after = [prompt("own message"), derived(C, (P, "branch"), (P, "fork"))]
    return [*before, *after], len(jsonl(*before))


@pytest.mark.parametrize("chunk", [1, 7, 64, 10**7])
def test_the_boundary_is_just_past_the_first_own_lineage_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chunk: int
) -> None:
    monkeypatch.setattr(script, "_BOUNDARY_CHUNK_BYTES", chunk)
    records, boundary = _copy_with_boundary()
    path = write_jsonl(tmp_path / f"{C}.jsonl", records)

    assert script.copy_boundary(str(path), C) == boundary


def test_there_is_no_boundary_until_the_own_lineage_is_written(tmp_path: Path) -> None:
    records, boundary = _copy_with_boundary()
    data = jsonl(*records)
    path = tmp_path / f"{C}.jsonl"

    # The record is still being written: part of it, then all but its newline.
    for written in (boundary - 40, boundary - 1):
        path.write_bytes(data[:written])
        assert script.copy_boundary(str(path), C) is None

    path.write_bytes(data[:boundary])
    assert script.copy_boundary(str(path), C) == boundary
    assert script.copy_boundary(str(tmp_path / "missing.jsonl"), C) is None


def test_a_fork_has_no_boundary_since_its_copied_records_follow_its_lineage(
    tmp_path: Path,
) -> None:
    path = write_jsonl(tmp_path / f"{C}.jsonl", _native_fork(C, P, P))

    assert script.own_lineage(str(path), C) == ([[P, "fork"]], None)


def test_a_lineage_record_missing_its_newline_is_not_read_yet(tmp_path: Path) -> None:
    records, boundary = _copy_with_boundary()
    path = tmp_path / f"{C}.jsonl"
    path.write_bytes(jsonl(*records)[: boundary - 1])

    assert script.own_lineage(str(path), C) == (None, None)

    path.write_bytes(jsonl(*records)[:boundary])
    assert script.own_lineage(str(path), C) == ([[P, "branch"]], boundary)


def test_a_thread_in_two_folders_is_read_from_the_one_written_last(
    tmp_path: Path,
) -> None:
    now = time.time()
    write_jsonl(tmp_path / "a" / f"{C}.jsonl", [prompt("old")], now - 60)
    newer = write_jsonl(tmp_path / "b" / f"{C}.jsonl", [prompt("new")], now)

    assert script._find_thread_file(str(tmp_path), "*/*.jsonl", C) == str(newer)


def test_the_ops_are_dispatched_by_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project, now = _tree(tmp_path)
    records, boundary = _copy_with_boundary()
    write_jsonl(project / f"{C}.jsonl", copy_records(C, P), now - 60)
    path = write_jsonl(tmp_path / "boundary.jsonl", records)

    def run(*argv: str) -> dict[str, Any]:
        monkeypatch.setattr(sys, "argv", ["script", *argv])
        script.main()
        line = capsys.readouterr().out.strip()
        return json.loads(line.removeprefix(script.SENTINEL))

    copies = run("find_copy_successors", str(tmp_path), "*/*.jsonl", P)

    assert [c["id"] for c in copies["copies"]] == [C]
    assert run("copy_boundary", str(path), C) == {"offset": boundary}
    assert run("copy_boundary", str(path), C2) == {"offset": None}


# ── the search reads the head first ──────────────────────────────────────────


def test_a_sibling_with_an_ordinary_head_is_decided_from_a_small_read(
    tmp_path: Path, bytes_read: list[int]
) -> None:
    project, now = _tree(tmp_path)
    write_jsonl(project / f"{F}.jsonl", [prompt("hi"), *_filler(300)], now - 60)

    assert _successors(tmp_path) == []
    assert bytes_read[0] <= script._HEAD_BYTES


def test_a_head_that_shows_nothing_is_read_wider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(script, "_HEAD_BYTES", 256)
    monkeypatch.setattr(script, "_COPY_HEAD_BYTES", 8 * 1024)
    project, now = _tree(tmp_path)
    # The first record fills the narrow head, and its tag lies past it.
    first = prompt("x" * 1000, forkedFrom={"sessionId": P})
    write_jsonl(
        project / f"{C}.jsonl",
        [first, derived(C, (P, "branch"), (P, "fork"))],
        now - 60,
    )

    assert _successors(tmp_path) == [C]


@pytest.mark.parametrize("via", ["fork", "clear"])
def test_a_tagged_successor_whose_lineage_is_in_its_head_is_rejected_from_it(
    tmp_path: Path, bytes_read: list[int], via: str
) -> None:
    project, now = _tree(tmp_path)
    write_jsonl(
        project / f"{F}.jsonl",
        [
            derived(F, (P, via)),
            *copied_turns(P),
            prompt("own message"),
            *_filler(300),
        ],
        now - 60,
    )

    assert _successors(tmp_path) == []
    assert bytes_read[0] <= script._HEAD_BYTES


def test_a_copy_whose_lineage_is_in_its_head_is_accepted_from_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_tail(path: str, thread_id: str) -> None:
        raise AssertionError("read the tail")

    monkeypatch.setattr(script, "own_lineage", no_tail)
    project, now = _tree(tmp_path)
    write_jsonl(project / f"{C}.jsonl", copy_records(C, P), now - 60)

    assert _successors(tmp_path) == [C]


# ── host answers ─────────────────────────────────────────────────────────────


def _local_source(config_dir: Path, thread: str = P) -> LocalTranscriptByteSource:
    return LocalTranscriptByteSource(CWD, thread, str(config_dir))


def test_the_local_source_answers_lineage_and_copies(tmp_path: Path) -> None:
    project, now = _tree(tmp_path / "projects")
    write_jsonl(project / f"{C}.jsonl", copy_records(C, P), now - 60)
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
    monkeypatch.setattr(script, "_HEAD_BYTES", 600)
    monkeypatch.setattr(script, "_COPY_HEAD_BYTES", 600)
    project, now = _tree(tmp_path / "projects")
    big_first_prompt = prompt("x" * 2000, forkedFrom={"sessionId": P})
    records = [big_first_prompt, derived(C, (P, "branch"))]
    write_jsonl(project / f"{C}.jsonl", records, now - 60)

    found = _local_source(tmp_path).thread_lineage(C)

    assert found is not None and found.copied is None
    assert found.lineage == ((P, "branch"),)
    assert found.boundary == len(jsonl(*records))


def test_the_local_source_finds_where_a_copys_own_records_start(
    tmp_path: Path,
) -> None:
    project, _ = _tree(tmp_path / "projects")
    records, boundary = _copy_with_boundary()
    write_jsonl(project / f"{C}.jsonl", records)

    assert _local_source(tmp_path, C).copy_boundary() == boundary
    assert _local_source(tmp_path, D).copy_boundary() is None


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


def test_the_registry_answers_nothing_without_a_readable_file(tmp_path: Path) -> None:
    (tmp_path / "sessions").mkdir()
    source = _local_source(tmp_path)

    assert source.live_thread_id(99, None) is None
    (tmp_path / "sessions" / "99.json").write_text("not json")
    assert source.live_thread_id(99, None) is None


@pytest.mark.parametrize(
    ("tmux", "pane", "answer"),
    [
        ("claude_code-ab:@0.%3", "%7", None),
        ("claude_code-ab:@0.%3", "%3", C),
        ("claude_code-ab:@0.%3", None, C),
        (None, "%3", None),
        (None, None, C),
    ],
)
def test_a_registry_file_answers_only_for_the_pane_it_names(
    tmp_path: Path, tmux: str | None, pane: str | None, answer: str | None
) -> None:
    (tmp_path / "sessions").mkdir()
    record = {"sessionId": C, **({"tmux": tmux} if tmux else {})}
    (tmp_path / "sessions" / "5.json").write_text(json.dumps(record))

    assert _local_source(tmp_path).live_thread_id(5, pane) == answer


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


def _target() -> SshLaunchTargetConfig:
    return SshLaunchTargetConfig(
        id="r", name="R", ssh_destination="h", ssh_bin="/bin/sh"
    )


def _remote_source(
    monkeypatch: pytest.MonkeyPatch, fs: MagicMock, root: MagicMock | None = None
) -> RemoteClaudeTranscriptByteSource:
    source = RemoteClaudeTranscriptByteSource(
        MagicMock(), "s1", P, _target(), "~/.claude"
    )
    source._fs = fs
    monkeypatch.setattr(
        source, "_resolved_config_root", root or MagicMock(return_value="~/.claude")
    )
    return source


def test_the_remote_source_reads_the_raw_answers_and_delegates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fs = MagicMock()
    fs.find_copy_successors.return_value = [{"id": C, "mtime": 1.0, "boundary": 7}]
    fs.copy_boundary.return_value = 99
    source = _remote_source(monkeypatch, fs)
    source._path = "/h/.claude/projects/-repo-app/p.jsonl"

    assert source.find_copy_successors(P) == [CopyCandidate(C, 1.0, 7)]
    assert source.copy_boundary() == 99
    fs.find_copy_successors.assert_called_once_with(
        "~/.claude", "projects/*/*.jsonl", P
    )
    fs.copy_boundary.assert_called_once_with(source._path, P)


def test_the_remote_source_degrades_without_a_config_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _remote_source(
        monkeypatch, MagicMock(), MagicMock(side_effect=RuntimeError("no home"))
    )

    assert source.find_copy_successors(P) == []


def test_the_remote_source_lets_a_host_that_could_not_be_asked_surface(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fs = MagicMock()
    fs.copy_boundary.side_effect = TranscriptUnavailableError("ssh is down")
    source = _remote_source(monkeypatch, fs)
    source._path = "/h/.claude/projects/-repo-app/p.jsonl"

    with pytest.raises(TranscriptUnavailableError):
        source.copy_boundary()


def test_the_remote_fs_returns_the_script_answers_as_they_are(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fs = RemoteTranscriptFilesystem(_target())
    calls: list[tuple[str, ...]] = []
    replies: list[dict[str, Any]] = [
        {"copies": [{"id": C, "mtime": 5}, {"id": 7}]},
        {"error": "boom"},
        {"offset": 12},
        {"offset": None},
    ]

    def fake_run(op: str, *args: str) -> dict[str, Any]:
        calls.append((op, *args))
        return replies.pop(0)

    monkeypatch.setattr(fs, "_run", fake_run)
    pattern = "projects/*/*.jsonl"

    assert fs.find_copy_successors("~/.claude", pattern, P) == [
        {"id": C, "mtime": 5},
        {"id": 7},
    ]
    assert fs.find_copy_successors("~/.claude", pattern, P) == []
    assert fs.copy_boundary("/p.jsonl", C) == 12
    assert fs.copy_boundary("/p.jsonl", C) is None  # a miss, not a failure
    assert calls[0] == ("find_copy_successors", "~/.claude", pattern, P)
    assert calls[2] == ("copy_boundary", "/p.jsonl", C)


def _run_as(
    monkeypatch: pytest.MonkeyPatch,
    outcome: subprocess.CompletedProcess[bytes] | Exception,
) -> None:
    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(remote_mod.subprocess, "run", fake_run)


@pytest.mark.parametrize(
    "outcome",
    [
        subprocess.CompletedProcess([], 255, stdout=b"", stderr=b"connection refused"),
        subprocess.CompletedProcess([], 0, stdout=b"no sentinel here", stderr=b""),
        subprocess.TimeoutExpired("ssh", 20),
        OSError("no ssh"),
    ],
    ids=["a failed exit", "bad output", "a timeout", "no ssh binary"],
)
def test_a_copy_boundary_the_host_could_not_give_raises(
    monkeypatch: pytest.MonkeyPatch,
    outcome: subprocess.CompletedProcess[bytes] | Exception,
) -> None:
    _run_as(monkeypatch, outcome)

    with pytest.raises(TranscriptUnavailableError):
        RemoteTranscriptFilesystem(_target()).copy_boundary("/p.jsonl", C)


def test_a_copy_boundary_the_host_reports_missing_is_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stdout = script.SENTINEL.encode() + json.dumps({"offset": None}).encode() + b"\n"
    _run_as(monkeypatch, subprocess.CompletedProcess([], 0, stdout=stdout, stderr=b""))

    assert RemoteTranscriptFilesystem(_target()).copy_boundary("/p.jsonl", C) is None


def test_the_script_answers_are_read_defensively() -> None:
    assert copy_candidates_from(
        [{"id": C, "mtime": 5}, {"id": 7, "mtime": 1}, {"id": D}, "x"]
    ) == [CopyCandidate(C, 5.0)]
    assert copy_candidates_from({"id": C}) == []
    assert thread_lineage_from(
        {
            "found": True,
            "copied": True,
            "lineage": [[P, "branch"], [P, None], ["short"], [7, "x"]],
        }
    ) == ThreadLineage(True, ((P, "branch"), (P, "")))
    assert thread_lineage_from({"found": True, "copied": "yes"}) == ThreadLineage(
        None, None
    )
    assert thread_lineage_from({"found": False}) is None


def test_a_boundary_survives_the_parse_and_only_an_offset_is_one() -> None:
    assert copy_candidates_from(
        [
            {"id": C, "mtime": 5, "boundary": 9},
            {"id": D, "mtime": 1, "boundary": 1.5},
            {"id": F, "mtime": 2, "boundary": True},
            {"id": C2, "mtime": 3, "boundary": "7"},
        ]
    ) == [
        CopyCandidate(C, 5.0, 9),
        CopyCandidate(D, 1.0),
        CopyCandidate(F, 2.0),
        CopyCandidate(C2, 3.0),
    ]
    found = {"found": True, "copied": True, "lineage": [[P, "branch"]]}
    assert thread_lineage_from({**found, "boundary": 12}) == ThreadLineage(
        True, ((P, "branch"),), 12
    )
    for bad in (True, 1.5, "12", None):
        assert thread_lineage_from({**found, "boundary": bad}) == ThreadLineage(
            True, ((P, "branch"),)
        )
