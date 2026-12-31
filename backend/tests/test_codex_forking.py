"""Which Codex binaries fork part of a thread, and what is read from one."""

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from openai_codex.generated.v2_all import Turn

from waypoint.backends.base import CompactionSummary, ForkPlan
from waypoint.backends.codex import forking
from waypoint.backends.codex.forking import CodexCut, CodexStart
from waypoint.backends.codex.plugin import CodexPlugin
from waypoint.backends.transcript_fs_remote import transcript_lines
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.schemas import (
    EventKind,
    EventRecord,
    ForkAtCompaction,
    ForkBefore,
    ForkFromCompaction,
    ForkFromMessage,
    ForkThrough,
)


@pytest.mark.parametrize(
    ("reported", "takes"),
    [
        ((0, 143, 0), True),
        ((0, 180, 1), True),
        ((0, 142, 9), False),
        ((0, 136, 0), False),
        # A version that cannot be read is too old.
        (None, False),
    ],
)
@pytest.mark.asyncio
async def test_a_binary_forks_part_of_a_thread_from_0_143(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reported: tuple[int, ...] | None,
    takes: bool,
) -> None:
    binary = tmp_path / "codex"
    binary.write_text("")
    asked: list[list[str]] = []

    def ask(argv: list[str]) -> tuple[int, ...] | None:
        asked.append(argv)
        return reported

    monkeypatch.setattr(forking, "_ask_version", ask)
    versions = forking.CodexVersions()

    assert await versions.takes_a_cut(str(binary), None, None) is takes
    assert await versions.takes_a_cut(str(binary), None, None) is takes
    # Only a version that was read is kept.
    assert asked == [[str(binary), "--version"]] * (1 if reported else 2)


@pytest.mark.asyncio
async def test_a_remote_binary_is_asked_inside_the_remote_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[list[str]] = []

    def run(argv: list[str], **kwargs: Any) -> Any:
        ran.append(argv)
        printed = "Welcome, ubuntu 22.04.1\ncodex-cli 0.150.0\n"
        return SimpleNamespace(returncode=0, stdout=printed)

    monkeypatch.setattr(forking.subprocess, "run", run)
    target = SshLaunchTargetConfig(id="t", name="T", ssh_destination="host")

    assert await forking.CodexVersions().takes_a_cut(None, target, "codex")

    [argv] = ran
    # An argument after the command is the remote shell's, and codex gets none.
    assert "codex --version" in argv[-1]


def _rollout(tmp_path: Path, *messages: str) -> str:
    path = tmp_path / "rollout.jsonl"
    records = [{"type": "response_item", "payload": {"text": 'a "compacted" word'}}]
    records += [{"type": "compacted", "payload": {"message": m}} for m in messages]
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    return str(path)


def test_the_summary_is_the_last_compactions_without_its_handoff(
    tmp_path: Path,
) -> None:
    handoff = "You can use this to assist with your own analysis:"
    rollout = _rollout(tmp_path, f"{handoff}\nfirst", f"{handoff}\nsecond")

    assert forking.read_summary(
        [forking.RolloutPart(rollout)], None
    ) == CompactionSummary("second")


def test_a_rollout_that_cannot_be_read_has_no_summary(tmp_path: Path) -> None:
    assert (
        forking.read_summary([forking.RolloutPart(str(tmp_path / "gone.jsonl"))], None)
        is None
    )
    assert forking.read_summary([forking.RolloutPart(_rollout(tmp_path))], None) is None


@pytest.mark.parametrize("remote", [False, True])
@pytest.mark.asyncio
async def test_a_version_that_could_not_be_read_is_asked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, remote: bool
) -> None:
    binary = tmp_path / "codex"
    binary.write_text("")
    answers = [None, (0, 150, 0)]
    monkeypatch.setattr(forking, "_ask_version", lambda argv: answers.pop(0))
    target = (
        SshLaunchTargetConfig(id="t", name="T", ssh_destination="host")
        if remote
        else None
    )
    versions = forking.CodexVersions()
    ask = lambda: versions.takes_a_cut(str(binary), target, "codex")  # noqa: E731

    assert await ask() is False
    assert await ask() is True
    assert await ask() is True
    assert answers == []


def _turn(turn_id: str, *items: dict[str, Any]) -> Turn:
    return Turn.model_validate(
        {
            "id": turn_id,
            "items": list(items),
            "status": "completed",
            "startedAt": 1_767_225_600,
        }
    )


def _asked(item_id: str, text: str) -> dict[str, Any]:
    return {
        "type": "userMessage",
        "id": item_id,
        "content": [{"type": "text", "text": text}],
    }


def _answered(item_id: str) -> dict[str, Any]:
    return {"type": "agentMessage", "id": item_id, "text": "ok"}


def _compacted(item_id: str) -> dict[str, Any]:
    return {"type": "contextCompaction", "id": item_id}


async def _copied(
    runtime: Any,
    session: Any,
    thread: Any,
    turn_ids: list[str] | None,
) -> tuple[dict[str, Any], ...]:
    if turn_ids is None:
        return ({"given": True},)
    return tuple({"turn": turn_id} for turn_id in turn_ids)


async def _plan(
    monkeypatch: pytest.MonkeyPatch,
    turns: list[Turn],
    start: Any,
    end: Any,
    *,
    takes_a_cut: bool = True,
    given: int = 0,
) -> ForkPlan:
    """The plan over ``turns`` and their events. ``given`` events of the conversation
    the thread was given come before the first turn."""
    events = [
        EventRecord(
            session_id="s",
            ts=datetime(2026, 1, 1, tzinfo=UTC),
            kind=kind,
            text=text,
            metadata={"item_id": item_id} if item_id else {},
            sequence=sequence,
        )
        for sequence, (kind, text, item_id) in enumerate(
            (
                (EventKind.USER_INPUT, "first", "u1"),
                (EventKind.AGENT_OUTPUT, "ok", "a1"),
                (EventKind.SYSTEM_NOTE, "Context compacted", "c1"),
                (EventKind.USER_INPUT, "after", "u2"),
                (EventKind.AGENT_OUTPUT, "ok", "a2"),
            ),
            start=1,
        )
    ]
    events[:0] = [
        EventRecord(
            session_id="s",
            ts=datetime(2025, 12, 31, tzinfo=UTC),
            kind=EventKind.USER_INPUT,
            text=f"given {number}",
            metadata={"item_id": f"g{number}"},
            sequence=number - given,
        )
        for number in range(1, given + 1)
    ]

    async def summary(*args: Any) -> CompactionSummary:
        return CompactionSummary("The summary.", keeps_messages=True)

    async def takes(*args: Any) -> bool:
        return takes_a_cut

    async def read_thread(*args: Any, **kwargs: Any) -> Any:
        return SimpleNamespace(turns=turns, path="/rollout")

    plugin: Any = SimpleNamespace(
        _takes_a_cut=takes,
        _read_session_thread=read_thread,
        _read_items=_copied,
        _read_summary=summary,
        compact_command="/compact",
        compaction_note="Context compacted",
    )
    runtime: Any = SimpleNamespace(
        storage=SimpleNamespace(
            list_events=lambda session_id: events,
            conversation_from=lambda session_id: 1 if given else None,
        ),
        _find_launch_target=lambda target_id: None,
    )
    session: Any = SimpleNamespace(id="s", launch_target_id=None)
    return await CodexPlugin.plan_fork(plugin, runtime, session, start, end)


_TURNS = [
    _turn("t1", _asked("u1", "first"), _answered("a1")),
    _turn("t2", _compacted("c1")),
    _turn("t3", _asked("u2", "after"), _answered("a2")),
]
_FROM = ForkFromCompaction(kind="compaction")
_AT = ForkAtCompaction(kind="compaction")


@pytest.mark.asyncio
async def test_the_points_of_a_fork_become_turns_of_the_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    to_now = await _plan(monkeypatch, _TURNS, _FROM, None)
    assert (to_now.kind, to_now.cut, to_now.summary) == (
        "compaction",
        None,
        "The summary.",
    )
    assert to_now.keeps_more
    assert sorted(to_now.sequences) == [4, 5]

    summary_only = await _plan(monkeypatch, _TURNS, _FROM, _AT)
    assert summary_only.cut == CodexCut("t2")
    assert not summary_only.sequences

    edit = await _plan(
        monkeypatch, _TURNS, _FROM, ForkBefore(kind="before", sequence=4)
    )
    assert (edit.to_compaction, edit.through_message) == (True, None)

    first = await _plan(
        monkeypatch, _TURNS, None, ForkThrough(kind="through", sequence=1)
    )
    assert (first.cut, sorted(first.sequences)) == (CodexCut("t1"), [1, 2])


@pytest.mark.asyncio
async def test_an_older_codex_starts_at_the_compaction_but_ends_only_now(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    to_now = await _plan(monkeypatch, _TURNS, _FROM, None, takes_a_cut=False)
    assert to_now.cut is None

    with pytest.raises(HTTPException) as excinfo:
        await _plan(monkeypatch, _TURNS, None, _AT, takes_a_cut=False)
    assert "0.143.0" in excinfo.value.detail


@pytest.mark.asyncio
async def test_a_compaction_inside_a_turn_cannot_end_a_fork(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    turns = [
        _turn("t1", _asked("u1", "first"), _compacted("c1"), _answered("a1")),
        _turn("t3", _asked("u2", "after"), _answered("a2")),
    ]

    with pytest.raises(HTTPException) as excinfo:
        await _plan(monkeypatch, turns, None, _AT)

    assert "did not end its turn" in excinfo.value.detail


# The same turns where the second one is an ordinary one.
_PLAIN_TURNS = [_TURNS[0], _turn("t2", _answered("c1")), _TURNS[2]]


def _starting_at(sequence: int) -> ForkFromMessage:
    return ForkFromMessage(kind="message", sequence=sequence)


@pytest.mark.asyncio
async def test_a_start_at_a_message_copies_from_its_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = await _plan(monkeypatch, _TURNS, _starting_at(4), None)

    assert (plan.kind, plan.from_message) == ("message", "after")
    assert plan.cut == CodexStart(({"turn": "t3"},))
    assert sorted(plan.sequences) == [4, 5]

    until = await _plan(
        monkeypatch,
        _PLAIN_TURNS,
        _starting_at(1),
        ForkThrough(kind="through", sequence=1),
    )
    # From the first turn, the thread's own fork takes it.
    assert (until.kind, until.cut) == ("message", CodexCut("t1"))
    assert (until.from_message, until.through_message) == ("first", "first")
    assert (await _plan(monkeypatch, _PLAIN_TURNS, _starting_at(1), None)).cut is None


@pytest.mark.asyncio
async def test_a_start_behind_a_compaction_or_on_an_older_codex_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(HTTPException) as excinfo:
        await _plan(monkeypatch, _TURNS, _starting_at(1), None)
    assert "already summarizes" in excinfo.value.detail

    with pytest.raises(HTTPException) as excinfo:
        await _plan(monkeypatch, _PLAIN_TURNS, _starting_at(4), None, takes_a_cut=False)
    assert "0.143.0" in excinfo.value.detail


@pytest.mark.asyncio
async def test_a_thread_that_was_given_items_forks_without_losing_or_leaking_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The events -1 and 0 are of the conversation the thread was given."""
    # The thread's own fork would take what it was given, which the page leaves out.
    own = await _plan(monkeypatch, _PLAIN_TURNS, _starting_at(1), None, given=2)
    assert own.cut == CodexStart(({"turn": "t1"}, {"turn": "t2"}, {"turn": "t3"}))
    assert sorted(own.sequences) == [1, 2, 3, 4, 5]

    # Editing its first message keeps what stands before it.
    edit = await _plan(
        monkeypatch,
        _PLAIN_TURNS,
        None,
        ForkBefore(kind="before", sequence=1),
        given=2,
    )
    assert (edit.kind, edit.cut) == ("through", CodexStart(({"given": True},)))
    assert edit.through_message is None
    assert sorted(edit.sequences) == [-1, 0]
    # A thread that was given nothing is left with nothing.
    bare = await _plan(
        monkeypatch, _PLAIN_TURNS, None, ForkBefore(kind="before", sequence=1)
    )
    assert bare.kind == "nothing"

    # An end at one of its own turns is the thread's own fork, which keeps both.
    through = await _plan(
        monkeypatch,
        _PLAIN_TURNS,
        None,
        ForkThrough(kind="through", sequence=1),
        given=2,
    )
    assert (through.cut, sorted(through.sequences)) == (
        CodexCut("t1"),
        [-1, 0, 1, 2],
    )


_FIXTURES = Path(__file__).parent / "fixtures"


def _records(version: str) -> list[bytes]:
    path = _FIXTURES / f"codex_fork_rollout_{version}.jsonl"
    return path.read_bytes().splitlines(keepends=True)


def _turn_ids(lines: list[bytes]) -> list[str]:
    payloads = [json.loads(line)["payload"] for line in lines]
    return [p["turn_id"] for p in payloads if p.get("type") == "task_started"]


def _said(items: tuple[dict[str, Any], ...]) -> list[str]:
    return [
        (
            f"{item['role']}: {item['content'][0]['text'].splitlines()[0]}"
            if item["type"] == "message"
            else item["type"]
        )
        for item in items
    ]


@pytest.mark.parametrize("version", ["0136", "0180"])
def test_a_copy_holds_what_was_said_and_done_in_its_turns(version: str) -> None:
    lines = _records(version)
    ids = _turn_ids(lines)

    items = forking.carried_items(lines, ids[1:4])

    assert _said(items) == [
        "user: code word TWO-22 RUNTWO",
        "function_call",
        "function_call",
        "function_call_output",
        "function_call_output",
        "assistant: SEEN ONE-11, TWO-22, TOOLOUT-70, TOOLOUT-71",
        "user: code word THREE-33 THINKHARD",
        "assistant: SEEN ONE-11, TWO-22, TOOLOUT-70, TOOLOUT-71, THREE-33",
        # A command the human ran is theirs.
        "user: <user_shell_command>",
    ]
    assert not any("id" in item for item in items)
    # From the first turn, what Codex wrote about the session stays behind.
    whole = forking.carried_items(lines, ids)
    assert _said(whole)[:2] == ["user: code word ONE-11", "assistant: SEEN ONE-11"]
    kinds = [part["type"] for part in whole[-2]["content"]]
    assert "input_image" in kinds


def _record(kind: str, payload: dict[str, Any]) -> bytes:
    return json.dumps({"type": kind, "payload": payload}).encode() + b"\n"


def test_what_a_thread_was_given_is_what_stands_before_its_first_turn() -> None:
    # A real rollout of a thread made by ``thread/inject_items``, after one turn.
    lines = _records("carried_0180")

    given = forking.carried_items(lines, None)

    assert _said(given) == [
        "user: Remember BRAVO-44. RUNTOOL",
        "function_call",
        "function_call_output",
        "assistant: SEEN ALPHA-73, BRAVO-44, TOOLOUT-70",
        "user: Remember this codeword: DELTA-22. Reply with just OK. THINKHARD",
        "assistant: SEEN ALPHA-73, BRAVO-44, TOOLOUT-70, DELTA-22",
    ]
    # Its own turn holds only what was said in it.
    own = forking.carried_items(lines, _turn_ids(lines))
    assert _said(own) == [
        "user: What do you remember?",
        "assistant: SEEN BRAVO-44, TOOLOUT-70, ALPHA-73, DELTA-22",
    ]


@pytest.mark.parametrize(
    ("extra", "turns", "why"),
    [
        ([], ["gone"], "not in it"),
        ([_record("response_item", {"type": "hologram"})], [], "kind 'hologram'"),
        ([_record("compacted", {"message": "summary"})], [], "compaction"),
        ([b"not json\n"], [], "not as expected"),
        (
            [_record("event_msg", {"type": "task_started", "turn_id": "empty"})],
            ["empty"],
            "no message",
        ),
    ],
)
def test_a_rollout_not_as_expected_is_refused(
    extra: list[bytes], turns: list[str], why: str
) -> None:
    lines = _records("0180")
    wanted = turns or _turn_ids(lines)[-1:]

    with pytest.raises(forking.RolloutFormatError, match=why):
        forking.carried_items([*lines, *extra], wanted)


def test_a_record_still_being_written_is_left_out() -> None:
    lines = _records("0180")
    last = _turn_ids(lines)[-1:]
    whole = forking.carried_items(lines, last)

    partial = [*lines, b'{"type": "response_item", "payload": {"ty']

    assert forking.carried_items(partial, last) == whole


@pytest.mark.asyncio
async def test_a_rollout_that_cannot_be_copied_from_is_named(tmp_path: Path) -> None:
    runtime: Any = SimpleNamespace(_find_launch_target=lambda target_id: None)
    session: Any = SimpleNamespace(launch_target_id=None)
    odd = tmp_path / "rollout.jsonl"
    odd.write_bytes(b"not json\n")
    plugin: Any = SimpleNamespace()
    plugin._history_parts = CodexPlugin._history_parts.__get__(plugin)

    async def read(path: str) -> Any:
        thread: Any = SimpleNamespace(path=path)
        return await CodexPlugin._read_items(plugin, runtime, session, thread, ["t3"])

    with pytest.raises(HTTPException) as excinfo:
        await read(str(odd))
    assert "newer Codex" in excinfo.value.detail

    for path in (str(tmp_path / "gone.jsonl"), ""):
        with pytest.raises(HTTPException) as excinfo:
            await read(path)
        assert excinfo.value.status_code == 409


def _native_fork() -> list[forking.RolloutPart]:
    """A real native fork of a thread that was given items, and that thread: the
    fork's file writes only what follows, and names the rest."""
    fork = _FIXTURES / "codex_fork_rollout_native_0177.jsonl"
    base = forking.history_base(transcript_lines(str(fork), None))
    assert base is not None
    given = _FIXTURES / "codex_fork_rollout_base_0177.jsonl"
    return [
        forking.RolloutPart(str(given), base[1]),
        forking.RolloutPart(str(fork)),
    ]


def _asked_of(items: tuple[dict[str, Any], ...]) -> list[str]:
    return [line for line in _said(items) if line.startswith("user")]


def test_a_native_fork_is_copied_from_with_the_history_it_continues() -> None:
    parts = _native_fork()
    ids = _turn_ids(list(forking.history_lines(parts, None)))

    # The thread it continues went on after the fork, which the fork does not hold.
    assert _asked_of(forking.read_items(parts, None, ids)) == [
        "user: What do you remember?",
        "user: Remember ECHO-40.",
        "user: What do you remember?",
        "user: Remember JULIET-80.",
    ]
    assert _asked_of(forking.read_items(parts, None, None)) == [
        "user: Remember BRAVO-20.",
        "user: Remember DELTA-30.",
    ]
    # Its own file alone does not hold the turns it continues.
    with pytest.raises(forking.RolloutFormatError, match="not in it"):
        forking.read_items(parts[1:], None, ids)
    short = forking.RolloutPart(parts[0].path, 10**9)
    with pytest.raises(forking.RolloutFormatError, match="does not reach"):
        forking.read_items([short, parts[1]], None, ids)


def test_a_summary_is_looked_for_only_in_the_history_that_is_the_threads(
    tmp_path: Path,
) -> None:
    before = _rollout(tmp_path, "before the fork")
    end = Path(before).stat().st_size
    with Path(before).open("a") as handle:
        handle.write('{"type":"compacted","payload":{"message":"after it"}}\n')
    own = tmp_path / "own.jsonl"
    own.write_text('{"type":"session_meta","payload":{}}\n')

    parts = [forking.RolloutPart(before, end), forking.RolloutPart(str(own))]

    assert forking.read_summary(parts, None) == CompactionSummary("before the fork")


@pytest.mark.asyncio
async def test_the_history_of_a_fork_of_a_fork_is_followed_to_its_start(
    tmp_path: Path,
) -> None:
    def thread(name: str, base: tuple[str, int] | None) -> Any:
        pointer = (
            {}
            if base is None
            else {"history_base": {"thread_id": base[0], "end_byte_offset": base[1]}}
        )
        path = tmp_path / f"{name}.jsonl"
        path.write_text(json.dumps({"type": "session_meta", "payload": pointer}) + "\n")
        return SimpleNamespace(path=str(path))

    threads = {"first": thread("first", None), "second": thread("second", ("first", 7))}

    async def read_thread(*args: Any, **kwargs: Any) -> Any:
        return threads[args[1]]

    plugin: Any = SimpleNamespace(_read_thread=read_thread)
    runtime: Any = SimpleNamespace(_find_launch_target=lambda target_id: None)
    session: Any = SimpleNamespace(launch_target_id=None, launch_env=None)

    parts = await CodexPlugin._history_parts(
        plugin, runtime, session, thread("third", ("second", 9))
    )

    assert [(Path(part.path).stem, part.end) for part in parts] == [
        ("first", 7),
        ("second", 9),
        ("third", None),
    ]


def test_what_codex_wrote_about_its_thread_stays_behind() -> None:
    context = {
        "type": "message",
        "role": "user",
        "content": [{"type": "input_text", "text": "# AGENTS.md instructions"}],
        "internal_chat_message_metadata_passthrough": {
            "content_item_kinds": [
                "agents_md.instructions",
                "environments.environment_context",
            ]
        },
    }
    said = {
        "type": "message",
        "role": "user",
        "content": [{"type": "input_text", "text": "hello"}],
    }
    lines = [
        _record("event_msg", {"type": "task_started", "turn_id": "t"}),
        _record("response_item", context),
        _record("response_item", said),
    ]

    assert _said(forking.carried_items(lines, ["t"])) == ["user: hello"]


@pytest.mark.parametrize(
    ("history", "keeps"),
    [
        (["asked", "SUMMARY"], True),
        # Only the summary, and what Codex wrote of the session itself.
        (["<environment_context>…", "SUMMARY"], False),
        ([], False),
    ],
)
def test_a_compaction_says_whether_it_kept_messages(
    tmp_path: Path, history: list[str], keeps: bool
) -> None:
    items = [
        {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": text}],
        }
        for text in history
    ]
    rollout = tmp_path / "rollout.jsonl"
    record = {"message": "SUMMARY", "replacement_history": items}
    rollout.write_text(json.dumps({"type": "compacted", "payload": record}) + "\n")

    made = forking.read_summary([forking.RolloutPart(str(rollout))], None)

    assert made == CompactionSummary("SUMMARY", keeps)
