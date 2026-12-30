"""An OpenCode conversation's turns, and the cut a fork names."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from waypoint.backends.base import ForkPlan
from waypoint.backends.opencode import forking
from waypoint.backends.opencode.plugin import OpenCodePlugin
from waypoint.schemas import (
    EventKind,
    EventRecord,
    ForkAtCompaction,
    ForkBefore,
    ForkFromCompaction,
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


async def _plan(messages: list[dict[str, Any]], start: Any, end: Any) -> ForkPlan:
    said, reply = EventKind.USER_INPUT, EventKind.AGENT_OUTPUT
    events = _events(
        (said, "first", {}),
        (reply, "ok", {"item_id": "p1"}),
        (EventKind.SYSTEM_NOTE, "Context compacted", {}),
        (said, "after", {}),
        (reply, "ok", {"item_id": "p9"}),
    )

    async def read_turns(*args: Any) -> forking.OpenCodeTurns:
        return forking.read_turns(messages)

    plugin: Any = SimpleNamespace(
        _read_turns=read_turns,
        compact_command="/compact",
        compaction_note="Context compacted",
    )
    runtime: Any = SimpleNamespace(
        storage=SimpleNamespace(list_events=lambda session_id: events)
    )
    session: Any = SimpleNamespace(id="s", status=SessionStatus.IDLE)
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
