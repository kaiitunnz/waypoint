"""Reading a Claude transcript's turns, and cutting one for a fork."""

import asyncio
import json
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from waypoint.backends.base import CompactionSummary, ForkPlan
from waypoint.backends.claude_code import forking
from waypoint.backends.claude_code.transcript_turns import (
    ClaudeTranscript,
    prompt_matches,
    scan_transcript,
)
from waypoint.backends.claude_code.turn_boundaries import answers_message
from waypoint.backends.transcript_fs_remote_script import (
    TranscriptFormatError,
    copy_prefix,
    copy_range,
    last_compaction,
)
from waypoint.fork_points import CompactionCommand
from waypoint.schemas import (
    EventKind,
    EventRecord,
    ForkAtCompaction,
    ForkBefore,
    ForkFromCompaction,
    ForkFromMessage,
    ForkThrough,
    SessionStatus,
)

_STAMP = "2026-01-01T00:00:{:02d}.000Z"


class Transcript:
    """Records as Claude writes them, chained by ``parentUuid``."""

    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []
        self._last: str | None = None

    def add(self, kind: str, *, chain: bool = True, **fields: Any) -> str:
        uuid = f"u{len(self.records)}"
        record = {
            "type": kind,
            "timestamp": _STAMP.format(len(self.records)),
            **fields,
        }
        if chain:
            record.update(uuid=uuid, parentUuid=self._last)
            self._last = uuid
        self.records.append(record)
        return uuid

    def prompt(self, text: Any, **fields: Any) -> str:
        return self.add(
            "user",
            message={"role": "user", "content": text},
            origin={"kind": "human"},
            promptSource="typed",
            **fields,
        )

    def say(self, message_id: str, text: str) -> str:
        return self.add(
            "assistant",
            message={"id": message_id, "content": [{"type": "text", "text": text}]},
        )

    def call(self, message_id: str, *tool_ids: str) -> str:
        blocks = [{"type": "tool_use", "id": tool, "name": "Bash"} for tool in tool_ids]
        return self.add("assistant", message={"id": message_id, "content": blocks})

    def result(self, tool_id: str) -> str:
        return self.add(
            "user",
            message={"content": [{"type": "tool_result", "tool_use_id": tool_id}]},
        )

    def turn_end(self) -> str:
        return self.add("system", subtype="turn_duration")

    def compact(
        self,
        summary: str,
        *,
        trigger: str = "manual",
        preserved: list[str] | None = None,
    ) -> None:
        self.add(
            "system",
            subtype="compact_boundary",
            compactMetadata={
                "trigger": trigger,
                "preservedMessages": {"uuids": preserved or []},
            },
        )
        self.add(
            "user",
            message={
                "content": f"Preamble\n\nSummary:\n{summary}\n\nIf you need specific details from before compaction, read it."
            },
            isCompactSummary=True,
        )
        if trigger == "manual":
            self.add("user", message={"content": "caveat"}, isMeta=True)
            self.add(
                "user",
                message={
                    "content": "<command-name>/compact</command-name>\n"
                    "<command-args>keep it</command-args>"
                },
            )
            self.add(
                "user",
                message={
                    "content": "<local-command-stdout>Compacted</local-command-stdout>"
                },
            )
            self.add("attachment", attachment={"type": "skill_listing"})

    def lines(self) -> list[bytes]:
        return [(json.dumps(record) + "\n").encode() for record in self.records]

    def scan(self) -> ClaudeTranscript:
        return scan_transcript(self.lines())

    def through(self, end: int) -> list[dict[str, Any]]:
        """The records a copy of the first ``end`` bytes holds."""
        data = b"".join(self.lines())[:end]
        return [json.loads(line) for line in data.splitlines()]


def _basic() -> Transcript:
    transcript = Transcript()
    transcript.add("queue-operation", chain=False, operation="enqueue")
    transcript.prompt("one")
    transcript.call("m1", "t1", "t2")
    transcript.result("t1")
    transcript.result("t2")
    transcript.say("m2", "done")
    transcript.turn_end()
    transcript.add("last-prompt", chain=False)
    transcript.prompt("two")
    transcript.say("m3", "ok")
    transcript.turn_end()
    return transcript


def test_a_turn_holds_its_calls_and_results_and_ends_at_its_last_record() -> None:
    transcript = _basic()

    scanned = transcript.scan()

    assert [turn.prompts for turn in scanned.turns] == [("one",), ("two",)]
    assert {"m1", "m2", "t1", "t2"} <= scanned.turns[0].keys
    assert "m3" not in scanned.turns[0].keys
    kept = transcript.through(scanned.ends[0])
    # The cut ends at the turn's last chain record.
    assert kept[-1]["subtype"] == "turn_duration"
    assert [r["type"] for r in kept].count("assistant") == 2
    assert scanned.ends[1] == len(b"".join(transcript.lines()))


def test_injected_records_do_not_open_a_turn() -> None:
    transcript = Transcript()
    transcript.prompt("one")
    transcript.add("user", message={"content": "Base directory…"}, isMeta=True)
    transcript.add(
        "user",
        message={
            "content": [{"type": "text", "text": "[Request interrupted by user]"}]
        },
    )
    transcript.add(
        "user",
        message={
            "content": "<bash-stdout>out</bash-stdout><bash-stderr></bash-stderr>"
        },
    )
    transcript.add(
        "attachment",
        attachment={
            "type": "queued_command",
            "prompt": "also this",
            "origin": {"kind": "human"},
        },
    )

    scanned = transcript.scan()

    assert [turn.prompts for turn in scanned.turns] == [("one", "also this")]


def test_notifications_and_shell_commands_open_turns() -> None:
    transcript = Transcript()
    transcript.prompt("one")
    transcript.turn_end()
    notification = transcript.add(
        "user",
        message={
            "content": "<task-notification>\n<task-id>a</task-id></task-notification>"
        },
        origin={"kind": "task-notification"},
    )
    shell = transcript.add("user", message={"content": "<bash-input>ls</bash-input>"})

    scanned = transcript.scan()

    assert len(scanned.turns) == 3
    assert notification in scanned.turns[1].keys
    assert scanned.turns[2].prompts == ("!ls",)
    assert shell in scanned.turns[2].keys


def test_a_manual_compaction_is_a_turn_and_its_cut_keeps_what_it_wrote() -> None:
    transcript = _basic()
    transcript.compact("First summary")
    transcript.prompt("three")
    transcript.say("m4", "ok")

    scanned = transcript.scan()

    assert [turn.compaction for turn in scanned.turns] == [False, False, True, False]
    assert scanned.turns[2].prompts == ("/compact keep it",)
    (compaction,) = scanned.compactions
    assert compaction.summary == "First summary"
    assert compaction.turn == 2
    assert compaction.at == datetime(2026, 1, 1, 0, 0, 11, tzinfo=UTC)
    kept = transcript.through(compaction.end)
    assert kept[-1]["type"] == "attachment"
    assert not any(r.get("message", {}).get("content") == "three" for r in kept)


def test_an_automatic_compaction_stays_in_its_turn_and_keeps_its_calls() -> None:
    transcript = Transcript()
    transcript.prompt("long job")
    call = transcript.call("m1", "t1")
    result = transcript.result("t1")
    transcript.compact("So far", trigger="auto", preserved=[call, result])
    transcript.say("m2", "finished")

    scanned = transcript.scan()

    assert len(scanned.turns) == 1
    (compaction,) = scanned.compactions
    assert compaction.turn == 0
    assert compaction.kept >= {"m1", "t1"}
    assert "m2" in compaction.after
    assert not compaction.after & {"m1", "t1"}
    assert transcript.through(compaction.end)[-1]["isCompactSummary"] is True
    assert scanned.ends[0] == len(b"".join(transcript.lines()))


def test_the_last_of_two_compactions_is_the_one_found(tmp_path: Path) -> None:
    transcript = _basic()
    transcript.compact("First")
    transcript.prompt("three")
    transcript.turn_end()
    transcript.compact("Second")

    assert [c.summary for c in transcript.scan().compactions] == ["First", "Second"]
    path = tmp_path / "t.jsonl"
    path.write_bytes(b"".join(transcript.lines()))
    second = [r for r in transcript.records if r.get("subtype") == "compact_boundary"][
        -1
    ]
    # A chunk smaller than a record still finds it.
    assert last_compaction(str(path), chunk_bytes=64) == second["timestamp"]
    assert last_compaction(str(path)) == second["timestamp"]


def test_a_quoted_or_subagent_boundary_is_no_compaction(tmp_path: Path) -> None:
    transcript = Transcript()
    transcript.prompt("what is compact_boundary?")
    transcript.say("m1", "a compact_boundary record")
    transcript.add("system", subtype="compact_boundary", isSidechain=True)
    path = tmp_path / "t.jsonl"
    path.write_bytes(b"".join(transcript.lines()))

    assert last_compaction(str(path)) is None
    assert transcript.scan().compactions == ()


def test_a_record_still_being_written_is_not_read() -> None:
    transcript = _basic()
    lines = transcript.lines()

    scanned = scan_transcript([*lines, b'{"type":"user","uuid":"half'])

    assert len(scanned.turns) == 2
    assert scanned.ends[-1] == len(b"".join(lines))


def test_a_copy_is_the_files_first_bytes(tmp_path: Path) -> None:
    source = tmp_path / "source.jsonl"
    source.write_bytes(b"one\ntwo\nthree\n")
    copy = tmp_path / "copy.jsonl"

    copy_prefix(str(source), str(copy), 8)

    assert copy.read_bytes() == b"one\ntwo\n"
    assert copy.stat().st_mode & 0o777 == 0o600
    assert source.read_bytes() == b"one\ntwo\nthree\n"
    with pytest.raises(OSError):
        copy_prefix(str(source), str(tmp_path / "long.jsonl"), 100)
    assert not (tmp_path / "long.jsonl").exists()
    assert list(tmp_path.glob("*.partial")) == []
    # A whole copy ends at the last line the source has finished.
    source.write_bytes(b"one\ntwo\nthr")
    copy_prefix(str(source), str(tmp_path / "lines.jsonl"), -1)
    assert (tmp_path / "lines.jsonl").read_bytes() == b"one\ntwo\n"
    source.write_bytes(b"x" * 200_000)
    copy_prefix(str(source), str(tmp_path / "none.jsonl"), -1)
    assert (tmp_path / "none.jsonl").read_bytes() == b""


@pytest.mark.parametrize(
    ("message", "prompt", "matches"),
    [
        ("Fix the\tbug", "Fix the bug", True),
        ("see this", "see this\n\nAttached files:\n- /tmp/a.txt", True),
        ("", "Attached files:\n- /tmp/a.txt", True),
        ("see this", "see that", False),
    ],
)
def test_a_message_matches_its_prompt(message: str, prompt: str, matches: bool) -> None:
    assert prompt_matches(message, prompt) is matches


def _events(*specs: tuple[EventKind, str, dict[str, Any]]) -> list[EventRecord]:
    return [
        EventRecord(
            session_id="s",
            ts=datetime(2026, 1, 1, tzinfo=UTC),
            kind=kind,
            text=text,
            metadata=metadata,
            sequence=sequence,
        )
        for sequence, (kind, text, metadata) in enumerate(specs, start=1)
    ]


def _planner(
    monkeypatch: pytest.MonkeyPatch,
    transcript: Transcript,
    events: list[EventRecord],
    conversation_from: int | None = None,
) -> Callable[..., ForkPlan]:
    scanned = transcript.scan()
    monkeypatch.setattr(forking, "_scan", lambda *args: scanned)
    runtime: Any = SimpleNamespace(
        storage=SimpleNamespace(
            list_events=lambda session_id: events,
            conversation_from=lambda session_id: conversation_from,
        )
    )
    session: Any = SimpleNamespace(
        id="s", status=SessionStatus.IDLE, awaiting_answer=False
    )
    plugin: Any = None
    command = CompactionCommand("/compact", "Context compacted")
    return lambda start, end: forking._plan(
        runtime, session, start, end, plugin, command
    )


def _compacted() -> tuple[Transcript, list[EventRecord]]:
    transcript = _basic()
    transcript.compact("First summary")
    transcript.prompt("three")
    transcript.say("m4", "ok")
    said = EventKind.USER_INPUT
    reply = EventKind.AGENT_OUTPUT
    events = _events(
        (said, "one", {}),
        (reply, "done", {"item_id": "m2"}),
        (said, "two", {}),
        (reply, "ok", {"item_id": "m3"}),
        (said, "/compact keep it", {}),
        (EventKind.SYSTEM_NOTE, "Context compacted", {}),
        (said, "three", {}),
        (reply, "ok", {"item_id": "m4"}),
    )
    return transcript, events


_FROM = ForkFromCompaction(kind="compaction")
_AT = ForkAtCompaction(kind="compaction")


def test_a_fork_from_the_compaction_to_now_copies_the_transcript_as_it_was_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transcript, events = _compacted()
    plan = _planner(monkeypatch, transcript, events)(_FROM, None)

    # What is written after the plan is read stays out of the copy.
    assert plan.cut == forking.ClaudeCut(transcript.scan().length)
    assert (plan.kind, plan.summary) == ("compaction", "First summary")
    assert sorted(plan.sequences) == [7, 8]


def test_a_fork_from_or_to_the_compaction_cuts_where_it_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transcript, events = _compacted()
    plan = _planner(monkeypatch, transcript, events)
    (compaction,) = transcript.scan().compactions

    summary_only = plan(_FROM, _AT)
    assert (summary_only.kind, summary_only.to_compaction) == ("compaction", True)
    assert summary_only.cut == forking.ClaudeCut(compaction.end)
    assert not summary_only.sequences

    all_before = plan(None, _AT)
    assert (all_before.kind, all_before.to_compaction) == ("through", True)
    assert all_before.cut == forking.ClaudeCut(compaction.end)
    assert sorted(all_before.sequences) == [1, 2, 3, 4, 5, 6]


def test_an_end_at_a_message_cuts_after_its_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transcript, events = _compacted()
    plan = _planner(monkeypatch, transcript, events)
    scanned = transcript.scan()

    early = plan(None, ForkThrough(kind="through", sequence=1))
    assert early.cut == forking.ClaudeCut(scanned.ends[0])
    assert early.through_message == "one"
    assert sorted(early.sequences) == [1, 2]

    since = plan(_FROM, ForkThrough(kind="through", sequence=7))
    assert (since.kind, since.cut) == ("compaction", forking.ClaudeCut(scanned.ends[3]))
    assert sorted(since.sequences) == [7, 8]

    assert plan(None, ForkBefore(kind="before", sequence=1)).kind == "nothing"

    # Before the first message after a manual compaction is at the compaction.
    edit = plan(_FROM, ForkBefore(kind="before", sequence=7))
    assert (edit.to_compaction, edit.through_message) == (True, None)


def test_a_fork_from_the_compaction_cannot_end_before_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = _planner(monkeypatch, *_compacted())

    with pytest.raises(HTTPException) as excinfo:
        plan(_FROM, ForkThrough(kind="through", sequence=1))

    assert "came after" in excinfo.value.detail


@pytest.mark.parametrize("start, end", [(_FROM, None), (None, _AT)])
def test_without_a_compaction_neither_point_is_there(
    monkeypatch: pytest.MonkeyPatch,
    start: ForkFromCompaction | None,
    end: ForkAtCompaction | None,
) -> None:
    events = _events((EventKind.USER_INPUT, "one", {}))

    with pytest.raises(HTTPException) as excinfo:
        _planner(monkeypatch, _basic(), events)(start, end)

    assert "no compaction" in excinfo.value.detail


# A conversation of the CLI's own making (2.1.358), scrubbed: seven turns with
# parallel calls, a subagent, a picture and thinking.
_FIXTURE = Path(__file__).parent / "fixtures" / "claude_fork_transcript.jsonl"


def _records(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def _blocks(records: list[dict[str, Any]]) -> list[str]:
    return [
        block["type"]
        for record in records
        if isinstance(content := record.get("message", {}).get("content"), list)
        for block in content
    ]


@pytest.mark.parametrize("first", [1, 2, 3, 5])
def test_a_copy_from_a_later_turn_is_a_conversation_of_its_own(
    tmp_path: Path, first: int
) -> None:
    source = scan_transcript(_FIXTURE.read_bytes().splitlines(keepends=True))
    out = tmp_path / "copy.jsonl"

    copy_range(str(_FIXTURE), str(out), source.ends[first - 1], -1)

    copied = _records(out)
    chain = [record for record in copied if "uuid" in record]
    assert (chain[0]["type"], chain[0]["parentUuid"]) == ("user", None)
    ids = {record["uuid"] for record in chain}
    assert all(record["parentUuid"] in ids for record in chain[1:])
    assert "thinking" not in _blocks(copied)
    assert out.stat().st_mode & 0o777 == 0o600
    # Read back, it holds the later turns, each with its prompt and calls.
    scanned = scan_transcript(out.read_bytes().splitlines(keepends=True))
    assert [turn.prompts for turn in scanned.turns] == [
        turn.prompts for turn in source.turns[first:]
    ]
    calls = [block for block in _blocks(copied) if block == "tool_use"]
    every = [block for block in _blocks(_records(_FIXTURE)) if block == "tool_use"]
    left_out = sum(len(source.turns[i].keys & _tool_ids()) for i in range(first))
    assert len(calls) == len(every) - left_out


def _tool_ids() -> set[str]:
    return {
        block["id"]
        for record in _records(_FIXTURE)
        if isinstance(content := record.get("message", {}).get("content"), list)
        for block in content
        if block["type"] == "tool_use"
    }


def test_a_copy_stops_at_the_end_it_is_given(tmp_path: Path) -> None:
    source = scan_transcript(_FIXTURE.read_bytes().splitlines(keepends=True))
    out = tmp_path / "copy.jsonl"

    copy_range(str(_FIXTURE), str(out), source.ends[1], source.ends[3])

    scanned = scan_transcript(out.read_bytes().splitlines(keepends=True))
    assert [turn.prompts for turn in scanned.turns] == [
        turn.prompts for turn in source.turns[2:4]
    ]


@pytest.mark.parametrize(
    "broken",
    [
        lambda record: record.pop("parentUuid", None),
        lambda record: (
            record.get("message", {}).update(content="a string")
            if record.get("type") == "assistant"
            else None
        ),
    ],
)
def test_a_transcript_in_another_format_is_refused_and_left_alone(
    tmp_path: Path, broken: Callable[[dict[str, Any]], object]
) -> None:
    records = _records(_FIXTURE)
    for record in records:
        broken(record)
    changed = tmp_path / "changed.jsonl"
    changed.write_text("".join(json.dumps(record) + "\n" for record in records))
    before = changed.read_bytes()

    with pytest.raises(TranscriptFormatError):
        copy_range(str(changed), str(tmp_path / "copy.jsonl"), 100, -1)

    assert changed.read_bytes() == before
    assert [path.name for path in tmp_path.iterdir()] == ["changed.jsonl"]


def test_a_start_at_a_message_copies_from_its_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transcript, events = _compacted()
    plan = _planner(monkeypatch, transcript, events)
    scanned = transcript.scan()

    def at(sequence: int) -> ForkFromMessage:
        return ForkFromMessage(kind="message", sequence=sequence)

    later = plan(at(7), None)
    assert (later.kind, later.from_message) == ("message", "three")
    assert later.cut == forking.ClaudeCut(scanned.length, scanned.ends[2])
    assert sorted(later.sequences) == [7, 8]

    early = plan(at(3), ForkThrough(kind="through", sequence=3))
    assert early.cut == forking.ClaudeCut(scanned.ends[1], scanned.ends[0])
    assert (early.from_message, early.through_message) == ("two", "two")
    assert sorted(early.sequences) == [3, 4]

    # From the first turn the copy is the conversation's own beginning.
    opening = plan(at(1), ForkThrough(kind="through", sequence=1))
    assert opening.cut == forking.ClaudeCut(scanned.ends[0])

    for sequence, end, why in (
        (1, None, "already summarizes"),
        (7, ForkThrough(kind="through", sequence=1), "would end before"),
    ):
        with pytest.raises(HTTPException) as excinfo:
            plan(at(sequence), end)
        assert why in excinfo.value.detail


def _from_a_compaction() -> tuple[Transcript, list[EventRecord]]:
    """A fork that started from a compaction, which kept the second exchange: its
    transcript still holds the first, and its page starts at what was kept."""
    transcript = Transcript()
    transcript.prompt("one")
    transcript.say("m1", "ok")
    kept = [transcript.prompt("two"), transcript.say("m2", "ok")]
    transcript.compact("Summary of one", preserved=kept)
    transcript.prompt("three")
    transcript.say("m3", "ok")
    said, reply = EventKind.USER_INPUT, EventKind.AGENT_OUTPUT
    events = _events(
        (EventKind.SYSTEM_NOTE, "Forked from “A”", {"kept_through": 4}),
        (EventKind.SYSTEM_NOTE, "Summary of one", {}),
        (said, "two", {}),
        (reply, "ok", {"item_id": "m2"}),
        (said, "three", {}),
        (reply, "ok", {"item_id": "m3"}),
    )
    return transcript, events


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (None, ForkThrough(kind="through", sequence=3)),
        (None, ForkThrough(kind="through", sequence=4)),
        (None, ForkBefore(kind="before", sequence=3)),
        (ForkFromMessage(kind="message", sequence=3), None),
    ],
)
def test_nothing_before_the_compaction_a_fork_started_at_is_cut(
    monkeypatch: pytest.MonkeyPatch, start: Any, end: Any
) -> None:
    plan = _planner(monkeypatch, *_from_a_compaction())

    with pytest.raises(HTTPException) as excinfo:
        plan(start, end)

    assert "from before the compaction" in excinfo.value.detail


def test_what_followed_that_compaction_can_still_be_cut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transcript, events = _from_a_compaction()
    plan = _planner(monkeypatch, transcript, events)
    scanned = transcript.scan()

    up_to = plan(None, ForkThrough(kind="through", sequence=5))
    assert up_to.cut == forking.ClaudeCut(scanned.ends[3])
    assert sorted(up_to.sequences) == [1, 2, 3, 4, 5, 6]

    # Before the first message since is at the compaction.
    edit = plan(None, ForkBefore(kind="before", sequence=5))
    assert edit.cut == forking.ClaudeCut(scanned.ends[2])
    assert sorted(edit.sequences) == [1, 2, 3, 4]

    later = plan(ForkFromMessage(kind="message", sequence=5), None)
    assert later.cut == forking.ClaudeCut(scanned.length, scanned.ends[2])


def test_the_answers_to_a_question_continue_its_turn() -> None:
    """What a claude_tty session writes: the popup is dismissed, and the answers
    are typed as a message of their own."""
    transcript = Transcript()
    transcript.prompt("ask me")
    transcript.add(
        "assistant",
        message={
            "id": "m1",
            "content": [{"type": "tool_use", "id": "q1", "name": "AskUserQuestion"}],
        },
    )
    transcript.result("q1")
    transcript.add(
        "user",
        message={
            "content": [
                {"type": "text", "text": "[Request interrupted by user for tool use]"}
            ]
        },
    )
    transcript.prompt(answers_message("One"))
    transcript.say("m2", "noted")

    scanned = transcript.scan()

    assert [turn.prompts for turn in scanned.turns] == [("ask me",)]
    assert {"m1", "q1", "m2"} <= scanned.turns[0].keys


@pytest.mark.parametrize(
    ("preserve", "keeps"), [("reply", True), ("attachment", False), (None, False)]
)
@pytest.mark.asyncio
async def test_a_compaction_says_whether_it_kept_messages(
    monkeypatch: pytest.MonkeyPatch, preserve: str | None, keeps: bool
) -> None:
    transcript = Transcript()
    transcript.prompt("one")
    records = {
        "reply": transcript.say("m1", "ok"),
        "attachment": transcript.add("attachment", attachment={"type": "file"}),
    }
    transcript.compact("Summary", preserved=[records[preserve]] if preserve else [])
    monkeypatch.setattr(forking, "_scan", lambda *args: transcript.scan())
    nothing: Any = None

    made = await forking.compaction_summary(nothing, nothing, nothing)

    assert made == CompactionSummary("Summary", keeps)


@pytest.mark.asyncio
async def test_a_cancelled_copy_is_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    started, release = threading.Event(), threading.Event()
    removed: list[str] = []

    class Source:
        def copy_as(self, thread_id: str, cut: forking.ClaudeCut) -> Any:
            started.set()
            release.wait(5)
            return SimpleNamespace(remove=lambda: removed.append(thread_id))

    monkeypatch.setattr(forking, "locate_transcript", lambda *args: Source())
    nothing: Any = None
    writing = asyncio.create_task(
        forking.write_cut(nothing, nothing, nothing, "new", forking.ClaudeCut(None))
    )
    await asyncio.to_thread(started.wait, 5)

    writing.cancel()
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await writing
    assert removed == ["new"]


def test_a_fork_takes_nothing_from_before_the_conversation_began(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said, reply = EventKind.USER_INPUT, EventKind.AGENT_OUTPUT
    events = _events(
        (said, "before /clear", {}),
        (reply, "ok", {"item_id": "old"}),
        (said, "one", {}),
        (reply, "done", {"item_id": "m2"}),
        (said, "two", {}),
        (reply, "ok", {"item_id": "m3"}),
    )
    plan = _planner(monkeypatch, _basic(), events, conversation_from=3)

    kept = plan(None, ForkThrough(kind="through", sequence=3))

    assert sorted(kept.sequences) == [3, 4]
