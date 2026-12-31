"""An OpenCode conversation's turns, and the cut a fork names."""

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import HTTPException

from waypoint.backends.base import CompactionSummary, ForkPlan
from waypoint.backends.opencode import forking
from waypoint.backends.opencode.plugin import OpenCodePlugin
from waypoint.schemas import (
    EventKind,
    EventRecord,
    ForkAtCompaction,
    ForkBefore,
    ForkCompactionOption,
    ForkFromCompaction,
    ForkFromMessage,
    ForkMessagesOption,
    ForkThrough,
    SessionStatus,
)


def _user(message_id: str, text: str) -> dict[str, Any]:
    return {"id": message_id, "type": "user", "text": text, "time": {"created": 1000}}


def _reply(message_id: str, *part_ids: str) -> dict[str, Any]:
    parts = [{"id": part_id} for part_id in part_ids]
    return {"id": message_id, "type": "assistant", "content": parts}


def _compaction(message_id: str, keep_id: str) -> dict[str, Any]:
    return {
        "id": message_id,
        "type": "compaction",
        "summary": "The summary.",
        "metadata": {"keepID": keep_id},
        "time": {"created": 2000},
    }


_CONVERSATION = [
    _user("m1", "first"),
    _reply("m2", "p1", "p2"),
    {"id": "m3", "type": "shell", "command": "ls", "shellID": "sh1"},
    _user("m4", "third"),
    _reply("m5", "p3"),
]


def test_a_turn_opens_at_a_prompt_or_a_command() -> None:
    read = forking.read_turns(_CONVERSATION)

    assert [turn.prompts for turn in read.turns] == [
        ("first",),
        ("!ls",),
        ("third",),
    ]
    assert read.turns[0].keys == {"m1", "m2", "p1", "p2"}
    assert "sh1" in read.turns[1].keys
    assert read.compaction is None


def test_a_cut_stops_before_the_next_turns_first_message() -> None:
    read = forking.read_turns(_CONVERSATION)

    assert read.cut_after(0) == forking.OpenCodeCut("m3")
    assert read.cut_after(1) == forking.OpenCodeCut("m4")
    # Nothing to leave out after the last turn.
    assert read.cut_after(2) == forking.OpenCodeCut(None)


def test_a_copied_messages_items_take_its_new_id() -> None:
    renamed = {"msg_old": "msg_new"}

    assert [
        forking.renamed_item_id(renamed, item_id)
        for item_id in ("msg_old:part", "msg_old", "other")
    ] == ["msg_new:part", "msg_new", None]


def test_a_picture_with_no_words_was_still_said() -> None:
    read = forking.read_turns(
        [
            {"id": "m1", "type": "user", "text": "", "files": [{"mime": "image/png"}]},
            _reply("m2", "p1"),
            _user("m3", "second"),
        ]
    )

    assert not read.begins_at(1)


def test_a_compaction_is_a_turn_that_names_what_it_kept() -> None:
    read = forking.read_turns(
        [*_CONVERSATION, _compaction("m6", "m4"), _user("m7", "after")]
    )

    compaction = read.compaction
    assert compaction is not None
    assert compaction.turn == 3 and read.turns[3].compaction
    assert compaction.summary == "The summary."
    assert compaction.kept == {"m4", "m5", "p3"}
    assert compaction.kept_prompts == ("third",)
    assert read.cut_after(compaction.turn) == forking.OpenCodeCut("m7")


def test_a_fork_maps_the_messages_it_copied_to_their_new_ids() -> None:
    copied = [{**message, "id": f"new-{message['id']}"} for message in _CONVERSATION]

    renamed = forking.renamed_messages(_CONVERSATION, copied[:3])

    assert renamed == {"m1": "new-m1", "m2": "new-m2", "m3": "new-m3"}
    # A message of another kind in the same place is not the one copied.
    assert forking.renamed_messages([_user("m1", "a")], [_reply("x")]) == {}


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


_COPY = forking.OpenCodeStart({"messages": []}, {})


async def _plan(
    messages: list[dict[str, Any]],
    start: Any,
    end: Any,
    status: SessionStatus = SessionStatus.IDLE,
    events: list[EventRecord] | None = None,
) -> ForkPlan:
    said, reply = EventKind.USER_INPUT, EventKind.AGENT_OUTPUT
    events = events or _events(
        (said, "first", {}),
        (reply, "ok", {"item_id": "p1"}),
        (EventKind.SYSTEM_NOTE, "Context compacted", {}),
        (said, "after", {}),
        (reply, "ok", {"item_id": "p9"}),
    )

    async def read_turns(*args: Any) -> forking.OpenCodeTurns:
        return forking.read_turns(messages)

    async def copy_turns(*args: Any) -> forking.OpenCodeStart:
        return _COPY

    plugin: Any = SimpleNamespace(
        _read_turns=read_turns,
        _copy_turns=copy_turns,
        compact_command="/compact",
        compaction_note="Context compacted",
    )
    runtime: Any = SimpleNamespace(
        storage=SimpleNamespace(list_events=lambda session_id: events)
    )
    session: Any = SimpleNamespace(id="s", status=status, awaiting_answer=False)
    return await OpenCodePlugin.plan_fork(plugin, runtime, session, start, end)


_COMPACTED = [
    _user("m1", "first"),
    _reply("m2", "p1"),
    _compaction("m6", "m2"),
    _user("m7", "after"),
    _reply("m8", "p9"),
]


@pytest.mark.asyncio
async def test_a_fork_from_a_compaction_or_to_one_cuts_at_its_messages() -> None:
    start = ForkFromCompaction(kind="compaction")
    at = ForkAtCompaction(kind="compaction")

    to_now = await _plan(_COMPACTED, start, None)
    assert (to_now.kind, to_now.cut, to_now.summary) == (
        "compaction",
        None,
        "The summary.",
    )
    assert sorted(to_now.sequences) == [2, 4, 5]

    summary_only = await _plan(_COMPACTED, start, at)
    assert summary_only.cut == forking.OpenCodeCut("m7")
    assert sorted(summary_only.sequences) == [2]

    all_before = await _plan(_COMPACTED, None, at)
    assert (all_before.kind, all_before.cut) == ("through", summary_only.cut)
    assert sorted(all_before.sequences) == [1, 2, 3]


@pytest.mark.asyncio
async def test_an_end_at_a_message_and_what_cannot_be_honoured() -> None:
    edit = await _plan(_COMPACTED, None, ForkBefore(kind="before", sequence=4))
    assert (edit.to_compaction, edit.through_message) == (True, None)

    first = await _plan(_COMPACTED, None, ForkThrough(kind="through", sequence=1))
    assert (first.cut, first.through_message) == (forking.OpenCodeCut("m6"), "first")

    with pytest.raises(HTTPException) as excinfo:
        await _plan(
            _COMPACTED,
            ForkFromCompaction(kind="compaction"),
            ForkThrough(kind="through", sequence=1),
        )
    assert "came after" in excinfo.value.detail

    with pytest.raises(HTTPException) as excinfo:
        await _plan(_CONVERSATION, None, ForkAtCompaction(kind="compaction"))
    assert "no compaction" in excinfo.value.detail


@pytest.mark.asyncio
async def test_a_compaction_its_turn_went_on_from_ends_no_fork() -> None:
    went_on = [
        _user("m1", "first"),
        _reply("m2", "p1"),
        _compaction("m6", "m2"),
        _reply("m7", "p7"),
    ]

    with pytest.raises(HTTPException) as excinfo:
        await _plan(went_on, None, ForkAtCompaction(kind="compaction"))

    assert "did not end its turn" in excinfo.value.detail


@pytest.mark.asyncio
async def test_a_switch_after_a_compaction_does_not_carry_its_turn_on() -> None:
    switched = [
        _user("m1", "first"),
        _reply("m2", "p1"),
        _compaction("m6", "m2"),
        {"type": "agent-switched", "id": "m6a", "agent": "plan"},
        {"type": "model-switched", "id": "m6b"},
        {"type": "synthetic", "id": "m6c", "text": "<background-result/>"},
        _user("m7", "after"),
        _reply("m8", "p9"),
    ]

    plan = await _plan(switched, None, ForkAtCompaction(kind="compaction"))

    assert (plan.to_compaction, plan.cut) == (True, forking.OpenCodeCut("m7"))


@pytest.mark.asyncio
async def test_opencode_offers_every_message_and_the_compaction_its_events_show() -> (
    None
):
    events = _events(
        (EventKind.USER_INPUT, "first", {}),
        (EventKind.SYSTEM_NOTE, "Session compacted", {}),
    )
    runtime: Any = SimpleNamespace(
        storage=SimpleNamespace(compaction_trace=lambda session_id, note: events)
    )
    session: Any = SimpleNamespace(id="s")
    plugin = OpenCodePlugin()

    options = await plugin.fork_options(runtime, session)

    assert options.messages == ForkMessagesOption(from_sequence=1)
    assert options.compaction == ForkCompactionOption(at=events[1].ts, ends=True)

    events += _events((EventKind.AGENT_OUTPUT, "went on", {}))
    options = await plugin.fork_options(runtime, session)
    assert options.compaction == ForkCompactionOption(at=events[1].ts, ends=False)


@pytest.mark.asyncio
async def test_a_turn_that_waits_on_an_approval_is_running() -> None:
    with pytest.raises(HTTPException) as excinfo:
        await _plan(
            _PLAIN,
            None,
            ForkThrough(kind="through", sequence=4),
            SessionStatus.WAITING_INPUT,
        )

    assert "still running" in excinfo.value.detail


_PLAIN = [
    _user("m1", "first"),
    _reply("m2", "p1"),
    _user("m7", "after"),
    _reply("m8", "p9"),
]


def _starting_at(sequence: int) -> ForkFromMessage:
    return ForkFromMessage(kind="message", sequence=sequence)


@pytest.mark.asyncio
async def test_a_start_at_a_later_message_is_imported() -> None:
    plan = await _plan(_PLAIN, _starting_at(4), None)

    assert (plan.kind, plan.from_message, plan.cut) == ("message", "after", _COPY)
    assert sorted(plan.sequences) == [4, 5]

    # From the first message, the server's own fork takes it.
    first = await _plan(
        _PLAIN, _starting_at(1), ForkThrough(kind="through", sequence=1)
    )
    assert (first.cut, first.through_message) == (forking.OpenCodeCut("m7"), "first")

    with pytest.raises(HTTPException) as excinfo:
        await _plan(_COMPACTED, _starting_at(1), None)
    assert "already summarizes" in excinfo.value.detail


_EXPORT = json.loads(
    (Path(__file__).parent / "fixtures" / "opencode_fork_export.json").read_text()
)
_OPENERS = [m["id"] for m in _EXPORT["messages"] if m["type"] == "user"]


def test_an_import_holds_the_chosen_turns_under_new_ids() -> None:
    start = forking.started_export(_EXPORT, _OPENERS[1], _OPENERS[3])

    messages = start.payload["messages"]
    assert [m["type"] for m in messages] == [
        "user",
        "assistant",
        "assistant",
        "idle",
        "user",
        "assistant",
        "idle",
    ]
    assert [m.get("text") for m in messages if m["type"] == "user"] == [
        "code word TWO-22 RUNTOOL",
        "code word THREE-33 THINKHARD",
    ]
    assert not any(
        part["type"] == "reasoning" for m in messages for part in m.get("content", ())
    )
    ids = [message["id"] for message in messages]
    assert list(start.renamed.values()) == ids
    # They keep their order and share no id with the source.
    assert ids == sorted(ids)
    assert not set(ids) & {message["id"] for message in _EXPORT["messages"]}
    info = start.payload["info"]
    assert info["id"] != _EXPORT["info"]["id"]
    assert (info["cost"], info["tokens"]["input"]) == (0, 0)
    assert (info["agent"], info["model"]) == (
        _EXPORT["info"]["agent"],
        _EXPORT["info"]["model"],
    )
    assert start.payload["location"] == _EXPORT["info"]["location"]


def test_what_opencode_said_before_a_message_goes_with_it() -> None:
    start = forking.started_export(_EXPORT, _OPENERS[0], _OPENERS[1])

    assert [m["type"] for m in start.payload["messages"]][:2] == ["synthetic", "user"]


def test_a_reply_that_was_only_reasoning_is_left_out() -> None:
    export = {
        "info": _EXPORT["info"],
        "messages": [
            {"id": "msg_1", "type": "user"},
            {"id": "msg_2", "type": "assistant", "content": [{"type": "reasoning"}]},
        ],
    }

    start = forking.started_export(export, "msg_1", None)

    assert [m["type"] for m in start.payload["messages"]] == ["user"]


@pytest.mark.parametrize(
    ("export", "why"),
    [
        (None, "not describe a session"),
        ({"info": {"id": "s"}, "messages": []}, "not describe a session"),
        ({"info": _EXPORT["info"], "messages": [{"id": 1}]}, "not list"),
        ({"info": _EXPORT["info"], "messages": []}, "turn of the conversation"),
        (
            {
                "info": _EXPORT["info"],
                "messages": [
                    {"id": "msg_1", "type": "user"},
                    {"id": "msg_2", "type": "assistant", "content": "text"},
                ],
            },
            "not a list of parts",
        ),
        (
            {"info": _EXPORT["info"], "messages": [{"id": "msg_1", "type": "idle"}]},
            "no message",
        ),
    ],
)
def test_an_export_not_as_expected_is_refused(export: Any, why: str) -> None:
    with pytest.raises(forking.ExportFormatError, match=why):
        forking.started_export(export, "msg_1", None)


@pytest.mark.asyncio
async def test_an_export_that_cannot_be_copied_from_is_named() -> None:
    read = forking.read_turns(_PLAIN)
    session: Any = SimpleNamespace(transport_state={"opencode_session_id": "ses_1"})

    async def copy(export: Any) -> Any:
        async def export_session(session_id: str) -> Any:
            if isinstance(export, Exception):
                raise export
            return export

        async def session_adapter(*args: Any) -> Any:
            return SimpleNamespace(export_session=export_session)

        plugin: Any = SimpleNamespace(session_adapter=session_adapter)
        return await OpenCodePlugin._copy_turns(
            plugin, cast(Any, None), session, read, 1, 1
        )

    with pytest.raises(HTTPException) as excinfo:
        await copy(RuntimeError("404 not found"))
    assert "did not export" in excinfo.value.detail

    with pytest.raises(HTTPException) as excinfo:
        await copy({"info": {}})
    assert "newer OpenCode" in excinfo.value.detail


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("start", "end"),
    [
        (None, ForkThrough(kind="through", sequence=3)),
        (None, ForkThrough(kind="through", sequence=4)),
        (None, ForkBefore(kind="before", sequence=3)),
        (_starting_at(3), None),
    ],
)
async def test_nothing_before_the_compaction_a_fork_started_at_is_cut(
    start: Any, end: Any
) -> None:
    """A fork that started from a compaction holds the messages it kept, and its
    record still holds those before them."""
    with pytest.raises(HTTPException) as excinfo:
        await _plan_from_a_compaction(start, end)

    assert "from before the compaction" in excinfo.value.detail


@pytest.mark.asyncio
async def test_what_followed_that_compaction_can_still_be_cut() -> None:
    up_to = await _plan_from_a_compaction(None, ForkThrough(kind="through", sequence=5))
    assert sorted(up_to.sequences) == [1, 2, 3, 4, 5, 6]

    # Before the first message since is at the compaction.
    edit = await _plan_from_a_compaction(None, ForkBefore(kind="before", sequence=5))
    assert edit.cut == forking.OpenCodeCut("m7")
    assert sorted(edit.sequences) == [1, 2, 3, 4]


async def _plan_from_a_compaction(start: Any, end: Any) -> ForkPlan:
    said, reply = EventKind.USER_INPUT, EventKind.AGENT_OUTPUT
    return await _plan(
        [
            _user("m1", "first"),
            _reply("m2", "p1"),
            _user("m3", "second"),
            _reply("m4", "p2"),
            _compaction("m6", "m3"),
            _user("m7", "after"),
            _reply("m8", "p9"),
        ],
        start,
        end,
        events=_events(
            (EventKind.SYSTEM_NOTE, "Forked from “A”", {"kept_through": 4}),
            (EventKind.SYSTEM_NOTE, "The summary.", {}),
            (said, "second", {}),
            (reply, "ok", {"item_id": "p2"}),
            (said, "after", {}),
            (reply, "ok", {"item_id": "p9"}),
        ),
    )


def test_only_what_opencode_told_the_model_for_a_message_goes_with_it() -> None:
    export = {
        "info": _EXPORT["info"],
        "messages": [
            {"id": "msg_1", "type": "user"},
            {"id": "msg_2", "type": "shell", "command": "echo x"},
            {"id": "msg_3", "type": "synthetic", "metadata": {"source": "shell"}},
            {"id": "msg_4", "type": "synthetic", "text": "You are in Plan mode."},
            {"id": "msg_5", "type": "synthetic", "metadata": {"source": "subagent"}},
            {"id": "msg_6", "type": "user", "text": "after"},
        ],
    }

    start = forking.started_export(export, "msg_6", None)

    messages = start.payload["messages"]
    assert [message.get("text") for message in messages] == [
        "You are in Plan mode.",
        "after",
    ]
    assert list(start.renamed) == ["msg_4", "msg_6"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kept_from", "keeps"),
    [
        ("m2", True),
        # Nothing but what OpenCode told the model, or nothing at all.
        ("m3", False),
        ("gone", False),
    ],
)
async def test_a_compaction_says_whether_it_kept_messages(
    kept_from: str, keeps: bool
) -> None:
    messages = [
        _user("m1", "first"),
        _reply("m2", "p1"),
        {"id": "m3", "type": "synthetic", "text": "a note"},
        _compaction("m6", kept_from),
    ]

    async def read_turns(*args: Any) -> forking.OpenCodeTurns:
        return forking.read_turns(messages)

    plugin: Any = SimpleNamespace(_read_turns=read_turns)
    nothing: Any = None

    made = await OpenCodePlugin.compaction_summary(plugin, nothing, nothing)

    assert made == CompactionSummary("The summary.", keeps)


def _shell(message_id: str, shell_id: str, background: bool = True) -> dict[str, Any]:
    message = {"id": message_id, "type": "shell", "command": "ls", "shellID": shell_id}
    return {**message, "metadata": {"background": True}} if background else message


def _result_of(message_id: str, shell_id: str) -> dict[str, Any]:
    metadata = {"source": "shell", "shellID": shell_id}
    return {"id": message_id, "type": "synthetic", "metadata": metadata}


# Two commands in a row, whose results OpenCode passes on with the next message.
_COMMANDS = [
    _user("m1", "first"),
    _reply("m2", "p1"),
    _shell("m3", "sh_1"),
    _shell("m4", "sh_2"),
    _result_of("m5", "sh_1"),
    _result_of("m6", "sh_2"),
    _user("m7", "after"),
]


def test_a_commands_result_is_copied_only_with_its_command() -> None:
    export = {"info": _EXPORT["info"], "messages": _COMMANDS}

    start = forking.started_export(export, "m4", None)

    assert list(start.renamed) == ["m4", "m6", "m7"]


def _command_events(*commands: str) -> list[EventRecord]:
    called: list[tuple[EventKind, str, dict[str, Any]]] = []
    for shell_id in commands:
        called.append((EventKind.USER_INPUT, "!ls", {"user_shell": True}))
        called.append((EventKind.TOOL_CALL, "ls", {"tool_use_id": shell_id}))
    return _events(
        (EventKind.USER_INPUT, "first", {}),
        (EventKind.AGENT_OUTPUT, "ok", {"item_id": "p1"}),
        *called,
        # An answer to a question the agent had asked, and the reply to it.
        (EventKind.USER_INPUT, "blue", {}),
        (EventKind.AGENT_OUTPUT, "ok", {"item_id": "p4"}),
    )


_MID_TURN = [*_COMMANDS[:3], _reply("m4", "p4")]

_IN_PLACE = [*_COMMANDS[:2], _shell("m3", "sh_1", background=False)]

_COMPACTED_COMMAND = [
    _user("m1", "first"),
    _reply("m2", "p1"),
    _compaction("m6", "none"),
    _shell("m7", "sh_1"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("messages", "commands", "start", "end", "kept"),
    [
        # The first command's result is passed on after the second.
        (_COMMANDS, ("sh_1", "sh_2"), None, 3, [1, 2]),
        (_COMMANDS, ("sh_1", "sh_2"), None, 5, [1, 2, 3, 4, 5, 6]),
        # No message since, so the agent has not heard of the command.
        (_COMMANDS[:3], ("sh_1",), _starting_at(1), None, [1, 2]),
        # What else stands in the command's turn, as of one run while the agent
        # works, is still the agent's.
        (_MID_TURN, ("sh_1",), None, 6, [1, 2, 5, 6]),
        # Nor is a command told of where a fork from a compaction runs to now.
        (
            _COMPACTED_COMMAND,
            ("sh_1",),
            ForkFromCompaction(kind="compaction"),
            None,
            [],
        ),
        # A command OpenCode sends in place is told of at once.
        (_IN_PLACE, ("sh_1",), _starting_at(1), None, [1, 2, 3, 4]),
        (_IN_PLACE, ("sh_1",), None, 3, [1, 2, 3, 4]),
    ],
)
async def test_a_cut_leaves_out_a_command_the_agent_was_not_told_of(
    messages: list[dict[str, Any]],
    commands: tuple[str, ...],
    start: Any,
    end: int | None,
    kept: list[int],
) -> None:
    plan = await _plan(
        messages,
        start,
        None if end is None else ForkThrough(kind="through", sequence=end),
        events=_command_events(*commands),
    )

    assert sorted(plan.sequences) == kept


@pytest.mark.asyncio
async def test_a_command_told_of_only_after_a_compaction_follows_its_summary() -> None:
    """A command run right before /compact: its result's note comes after it."""
    said, reply = EventKind.USER_INPUT, EventKind.AGENT_OUTPUT
    plan = await _plan(
        [
            _user("m1", "first"),
            _reply("m2", "p1"),
            _shell("m3", "sh_1"),
            _compaction("m4", "gone"),
            _result_of("m5", "sh_1"),
            _user("m7", "after"),
            _reply("m8", "p9"),
        ],
        ForkFromCompaction(kind="compaction"),
        None,
        events=_events(
            (said, "first", {}),
            (reply, "ok", {"item_id": "p1"}),
            (said, "!ls", {"user_shell": True}),
            (EventKind.TOOL_CALL, "ls", {"tool_use_id": "sh_1"}),
            (EventKind.SYSTEM_NOTE, "Context compacted", {}),
            (said, "after", {}),
            (reply, "ok", {"item_id": "p9"}),
        ),
    )

    assert sorted(plan.sequences) == [3, 4, 6, 7]
