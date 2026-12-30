"""The hook's filed requests and the transcripts' pending calls, read as one set of
candidates for a dialog. Real files stand in for the session host's."""

import os
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from claude_tty_transcripts import (
    CWD,
    append,
    jsonl,
    result,
    session_tree,
    use,
    write_request,
    write_subagent,
)
from waypoint.backends.claude_tty.approval_hook import REQUEST_LIMIT
from waypoint.backends.claude_tty.byte_source import Absent, FolderListing
from waypoint.backends.claude_tty.call_source import CombinedCalls
from waypoint.backends.claude_tty.hook_calls import HookCalls
from waypoint.backends.claude_tty.pending_calls import PendingCall, TranscriptCalls

BASH = {"command": "mkdir -p probe_dir_one", "description": "Create probe dir"}


class Host:
    """A session's transcripts and hook folder on disk."""

    def __init__(self, tmp_path: Path, hooked: bool = True) -> None:
        self.source, self.main = session_tree(tmp_path)
        self.folder = tmp_path / "hook"
        self.requests = self.folder / "requests"
        self.requests.mkdir(parents=True)
        self.hooked = hooked
        self.hooks = HookCalls(self.source, self._folder)
        self.calls = CombinedCalls(TranscriptCalls(self.source), self.hooks)

    def _folder(self) -> str | None:
        return str(self.folder) if self.hooked else None

    def file(
        self,
        name: str,
        tool_input: dict[str, Any] = BASH,
        tool: str = "Bash",
        at: float | None = None,
        **fields: Any,
    ) -> str:
        """A request as the hook files it, made ``at`` (now by default)."""
        path = write_request(self.requests / f"{name}.json", tool_input, tool, **fields)
        if at is not None:
            os.utime(path, (at, at))
        return str(path)

    def filed(self) -> list[str]:
        return sorted(p.name for p in self.requests.iterdir())

    def look(self, agent: str | None = None) -> list[PendingCall]:
        return self.calls.candidates(agent)


def _ids(calls: list[PendingCall]) -> list[tuple[str | None, str | None]]:
    """Each call as ``(its record's id, its request file)``."""
    return [
        (c.tool_use_id, c.request_file and os.path.basename(c.request_file))
        for c in calls
    ]


def test_a_filed_request_is_a_call_before_the_transcript_has_it(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    made = time.time() - 5
    path = host.file("a", at=made)

    (call,) = host.look()

    assert (call.tool_use_id, call.request_file) == (None, path)
    assert (call.name, call.input, call.cwd) == ("Bash", BASH, CWD)
    assert call.made_at == pytest.approx(made, abs=1.0)
    assert call.key == path


def test_a_record_of_a_filed_call_is_the_same_call(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.file("a")
    append(host.main, use("t1", "Bash", BASH))

    assert _ids(host.look()) == [("t1", "a.json")]


def test_a_record_that_differs_stays_a_call_of_its_own(tmp_path: Path) -> None:
    # A PreToolUse hook can rewrite what Claude runs: the hook files the rewrite,
    # the transcript keeps what the model asked.
    host = Host(tmp_path)
    host.file("a", {**BASH, "timeout": 90000})
    append(host.main, use("t1", "Bash", BASH))

    assert _ids(host.look()) == [(None, "a.json"), ("t1", None)]


def test_requests_and_records_pair_one_to_one(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.file("a", at=time.time() - 2)
    host.file("b")
    append(host.main, use("t1", "Bash", BASH))

    assert _ids(host.look()) == [("t1", "a.json"), (None, "b.json")]


def test_an_excluded_record_takes_no_live_request_with_it(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.file("a")
    append(host.main, use("answered", "Bash", BASH))

    assert _ids(host.calls.candidates(None, {"answered"})) == [(None, "a.json")]


def test_a_launch_without_the_hook_reads_the_transcript_alone(tmp_path: Path) -> None:
    host = Host(tmp_path, hooked=False)
    host.file("a", {"command": "echo forged"})
    append(host.main, use("t1", "Bash", BASH))

    assert _ids(host.look()) == [("t1", None)]
    assert host.calls.readable()


@pytest.mark.parametrize(
    "content",
    [b"{", b"[1]", b'{"hook_event_name": "PermissionRequest", "tool_name": 1}'],
)
def test_a_request_that_cannot_be_read_leaves_the_transcript_alone(
    tmp_path: Path, content: bytes
) -> None:
    host = Host(tmp_path)
    host.file("a", {"command": "other"})
    (host.requests / "b.json").write_bytes(content)
    append(host.main, use("t1", "Bash", BASH))

    assert _ids(host.look()) == [("t1", None)]
    assert not host.calls.readable()


def test_a_request_cut_at_the_limit_leaves_the_transcript_alone(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.file("a", {"command": "x" * REQUEST_LIMIT})
    append(host.main, use("t1", "Bash", BASH))

    assert _ids(host.look()) == [("t1", None)]
    assert not host.calls.readable()


def test_a_folder_that_cannot_be_listed_leaves_the_transcript_alone(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    host.requests.rmdir()
    host.requests.write_text("not a folder")
    append(host.main, use("t1", "Bash", BASH))

    assert _ids(host.look()) == [("t1", None)]
    assert not host.calls.readable()


def test_a_folder_that_is_gone_holds_no_requests(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.requests.rmdir()

    assert host.look() == []
    assert host.calls.readable()


@pytest.mark.parametrize(
    "fields",
    [
        {"hook_event_name": "PreToolUse"},
        {"tool_name": "AskUserQuestion"},
    ],
)
def test_what_is_no_permission_request_is_not_a_call(
    tmp_path: Path, fields: dict[str, Any]
) -> None:
    host = Host(tmp_path)
    host.file("a", **fields)

    assert host.look() == []
    assert host.calls.readable()


def test_a_subagents_request_is_its_alone(tmp_path: Path) -> None:
    host = Host(tmp_path)
    path = write_subagent(host.main, "a1", "general-purpose", b"")
    host.file("a", agent_id="a1", agent_type="general-purpose")

    assert host.look() == []
    (call,) = host.look("general-purpose")
    assert call.transcript == str(path)


def test_one_look_lists_the_subagents_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = Host(tmp_path)
    write_subagent(host.main, "a1", "general-purpose", jsonl(use("sub", "Bash", BASH)))
    host.file("a", agent_id="a1", agent_type="general-purpose")
    listed: list[None] = []
    list_subagents = host.source.list_subagents

    def counted() -> Any:
        listed.append(None)
        return list_subagents()

    monkeypatch.setattr(host.source, "list_subagents", counted)

    assert _ids(host.look("general-purpose")) == [("sub", "a.json")]
    assert len(listed) == 1


def test_a_finished_subagents_request_is_dropped(tmp_path: Path) -> None:
    host = Host(tmp_path)
    write_subagent(host.main, "a1", "general-purpose", b"", meta={"finished": True})
    host.file("a", agent_id="a1", agent_type="general-purpose")

    assert host.look("general-purpose") == []
    assert host.calls.readable()


def test_a_request_of_an_unknown_subagent_leaves_the_transcript_alone(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    write_subagent(host.main, "a1", "general-purpose", jsonl(use("sub", "Bash", BASH)))
    host.file("a", agent_id="nobody", agent_type="general-purpose")

    assert _ids(host.look("general-purpose")) == [("sub", None)]
    assert not host.calls.readable()


def test_a_request_older_than_an_empty_composer_was_answered(tmp_path: Path) -> None:
    host = Host(tmp_path)
    now = time.time()
    host.file("old", at=now - 30)
    host.file("new", {"command": "ls"}, at=now - 1)
    host.calls.note_clear(now - 2)

    assert _ids(host.look()) == [(None, "new.json")]
    assert host.filed() == ["new.json"]


def test_a_request_filed_just_before_an_empty_composer_is_kept(tmp_path: Path) -> None:
    host = Host(tmp_path)
    now = time.time()
    host.file("a", at=now - 1)
    host.calls.note_clear(now)

    assert len(host.look()) == 1


def test_answering_a_filed_call_removes_its_file(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.file("a")
    (call,) = host.look()

    host.calls.consume(call)
    host.calls.flush()

    assert host.filed() == []


def test_the_late_record_of_an_answered_request_is_not_asking(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.file("a")
    (call,) = host.look()
    host.calls.consume(call)
    append(host.main, use("late", "Bash", BASH))

    assert host.look() == []
    # It stays gone: the record is remembered by its id from then on.
    assert host.look() == []


def test_the_late_request_of_an_answered_record_is_not_asking(tmp_path: Path) -> None:
    host = Host(tmp_path)
    append(host.main, use("t1", "Bash", BASH))
    (call,) = host.look()
    host.calls.consume(call)
    append(host.main, result("t1"))
    host.file("late", at=time.time() - 1)

    assert host.look() == []
    assert host.filed() == []


@pytest.mark.parametrize("known", ["filed", "recorded"])
def test_the_same_call_made_after_an_answer_asks_anew(
    tmp_path: Path, known: str
) -> None:
    host = Host(tmp_path)
    if known == "filed":
        host.file("a")
    else:
        append(host.main, use("t1", "Bash", BASH))
    (call,) = host.look()
    host.calls.consume(call)
    # Its other record never showed up unresolved; the command then runs again.
    if known == "recorded":
        append(host.main, result("t1"))
    else:
        append(host.main, use("t1", "Bash", BASH), result("t1"))
    later = datetime.now(UTC) + timedelta(seconds=5)
    append(host.main, use("t2", "Bash", BASH, msg="msg-2", at=later))
    host.file("b", at=later.timestamp())

    assert _ids(host.look()) == [("t2", "b.json")]


def test_one_answer_spends_one_counterpart(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.file("a")
    (call,) = host.look()
    host.calls.consume(call)
    host.file("b")
    append(host.main, use("late", "Bash", BASH))

    assert _ids(host.look()) == [(None, "b.json")]


def test_discarding_the_requests_empties_the_folder(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.file("a")
    host.file("b")

    host.calls.discard_requests()

    assert host.filed() == []


def test_only_a_recorded_call_can_be_resolved(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.file("a")
    (call,) = host.look()
    assert not host.calls.is_resolved(call)

    append(host.main, use("t1", "Bash", BASH))
    (paired,) = host.look()
    append(host.main, result("t1"))

    assert host.calls.is_resolved(paired)


@pytest.mark.parametrize("skew", [-3600.0, 3600.0])
def test_requests_are_aged_by_the_clock_of_the_host_that_filed_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, skew: float
) -> None:
    host = Host(tmp_path)
    now = time.time()
    host.file("old", at=now - 30)
    host.file("new", {"command": "ls"}, at=now - 1)
    list_folder = host.source.list_folder

    def on_a_host_off_by_skew(path: str) -> FolderListing:
        listing = list_folder(path)
        assert listing is not None
        shifted = [
            f._replace(mtime_ns=f.mtime_ns + int(skew * 1e9)) for f in listing.files
        ]
        return FolderListing(shifted, listing.now + skew)

    monkeypatch.setattr(host.source, "list_folder", on_a_host_off_by_skew)
    host.calls.note_clear(now - 2)

    (call,) = host.look()

    assert host.filed() == ["new.json"]
    assert call.made_at == pytest.approx(now - 1 + skew, abs=1.0)


def test_two_looks_at_once_take_turns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = Host(tmp_path)
    host.file("a")
    inside, release = threading.Event(), threading.Event()
    read_whole, list_folder = host.source.read_whole, host.source.list_folder
    listed: list[str] = []

    def slow(path: str, limit: int) -> bytes | Absent | None:
        inside.set()
        release.wait(10)
        return read_whole(path, limit)

    def counted(path: str) -> FolderListing | None:
        listed.append(path)
        return list_folder(path)

    monkeypatch.setattr(host.source, "read_whole", slow)
    monkeypatch.setattr(host.source, "list_folder", counted)
    look = (None, host.source.list_subagents, lambda *_: False)
    first = threading.Thread(target=host.hooks.pending, args=look)
    second = threading.Thread(target=host.hooks.pending, args=look)

    first.start()
    assert inside.wait(10)
    second.start()
    second.join(0.3)
    waited, looks = second.is_alive(), len(listed)
    release.set()
    first.join(10)
    second.join(10)

    assert (waited, looks, len(listed)) == (True, 1, 2)


def test_a_subagents_request_is_found_by_its_name_too(tmp_path: Path) -> None:
    host = Host(tmp_path)
    write_subagent(host.main, "a1", "general-purpose", b"", meta={"name": "helper"})
    host.file("a", agent_id="a1")

    assert len(host.look("helper")) == 1
    assert host.look("another") == []
