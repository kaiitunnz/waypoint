"""Placing a session's events among its agent's turns, and cutting between them."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from waypoint.backends.opencode.forking import opencode_keys
from waypoint.events import (
    FORK_FAILED_METHOD,
    FORK_SUMMARY_METHOD,
    NOT_DELIVERED_KEY,
    USER_SHELL_REFUSED_KEY,
)
from waypoint.fork_points import (
    BEFORE,
    AgentTurn,
    CompactionCommand,
    CompactionPoint,
    TurnMap,
    map_events,
    noted_compaction,
    plan_turns,
    turn_running,
)
from waypoint.schemas import (
    EventKind,
    EventRecord,
    ForkAtCompaction,
    ForkBefore,
    ForkCompactionOption,
    ForkFromCompaction,
    ForkFromMessage,
    ForkThrough,
    SessionStatus,
)

_START = datetime(2026, 1, 1, tzinfo=UTC)
_COMPACTION = CompactionCommand("/compact", "Context compacted")


def _event(
    sequence: int,
    kind: EventKind,
    text: str = "",
    seconds: float | None = None,
    **metadata: Any,
) -> EventRecord:
    return EventRecord(
        session_id="s",
        ts=_START + timedelta(seconds=sequence if seconds is None else seconds),
        kind=kind,
        text=text,
        metadata=metadata,
        sequence=sequence,
    )


def said(sequence: int, text: str, **metadata: Any) -> EventRecord:
    return _event(sequence, EventKind.USER_INPUT, text, **metadata)


def reply(sequence: int, item: str, text: str = "ok") -> EventRecord:
    return _event(sequence, EventKind.AGENT_OUTPUT, text, item_id=item)


def call(sequence: int, tool: str) -> EventRecord:
    return _event(sequence, EventKind.TOOL_CALL, "Bash", tool_use_id=tool)


def result(sequence: int, tool: str) -> EventRecord:
    return _event(sequence, EventKind.TOOL_RESULT, "out", tool_use_id=tool)


def note(sequence: int, text: str, **metadata: Any) -> EventRecord:
    return _event(sequence, EventKind.SYSTEM_NOTE, text, **metadata)


def done(sequence: int) -> EventRecord:
    return note(sequence, "Turn complete", method="result", status="idle")


def turn(prompt: str, *keys: str) -> AgentTurn:
    return AgentTurn(keys=frozenset(keys), prompts=(prompt,))


def placed(turn_map: TurnMap) -> list[int]:
    return list(turn_map.turns)


def through(sequence: int) -> ForkThrough:
    return ForkThrough(kind="through", sequence=sequence)


def before(sequence: int) -> ForkBefore:
    return ForkBefore(kind="before", sequence=sequence)


def kept(turn_map: TurnMap, sequence: int, *, running: bool = False) -> list[int]:
    turn = turn_map.turns_through(through(sequence), running=running)
    return sorted(turn_map.sequences(turn_map.through(turn)))


def _two_turns() -> list[EventRecord]:
    return [
        note(1, "Session started"),
        said(2, "first"),
        call(3, "t1"),
        result(4, "t1"),
        reply(5, "m1"),
        done(6),
        said(7, "second"),
        reply(8, "m2"),
        done(9),
    ]


def test_events_follow_their_ids_messages_and_neighbours() -> None:
    turn_map = map_events(
        _two_turns(), [turn("first", "t1", "m1"), turn("second", "m2")]
    )

    assert placed(turn_map) == [BEFORE, 0, 0, 0, 0, 0, 1, 1, 1]


def test_a_cut_keeps_whole_turns_and_what_came_before_them() -> None:
    turn_map = map_events(
        _two_turns(), [turn("first", "t1", "m1"), turn("second", "m2")]
    )

    # A message inside a turn keeps the whole turn, tool results included.
    assert kept(turn_map, 3) == [1, 2, 3, 4, 5, 6]
    assert kept(turn_map, 2) == [1, 2, 3, 4, 5, 6]
    assert kept(turn_map, 8) == [1, 2, 3, 4, 5, 6, 7, 8, 9]


def test_a_message_sent_again_takes_the_later_turn() -> None:
    events = [
        said(1, "again"),
        note(2, "Interrupted", status="interrupted"),
        said(3, "again"),
        reply(4, "m2"),
    ]

    turn_map = map_events(events, [turn("again"), turn("again", "m2")])

    assert placed(turn_map) == [0, 0, 1, 1]


def test_a_queued_message_does_not_end_the_turn_it_was_sent_during() -> None:
    events = [
        said(1, "first"),
        reply(2, "m1"),
        said(3, "next"),
        reply(4, "m1b"),
        done(5),
        reply(6, "m2"),
    ]

    turn_map = map_events(events, [turn("first", "m1", "m1b"), turn("next", "m2")])

    assert kept(turn_map, 1) == [1, 2, 4, 5]
    assert kept(turn_map, 6) == [1, 2, 3, 4, 5, 6]


def test_a_message_the_agent_never_took_is_left_out_and_refused() -> None:
    events = [
        said(1, "held back"),
        note(
            2, "Message not delivered: a dialog opened first", **{NOT_DELIVERED_KEY: 1}
        ),
        said(3, "!ls"),
        note(4, "Command not run: busy", **{USER_SHELL_REFUSED_KEY: 3}),
        said(5, "old style"),
        note(6, "Message not delivered: the pane did not take it"),
        said(7, "first"),
        reply(8, "m1"),
        done(9),
        said(10, "second"),
        reply(11, "m2"),
    ]

    turn_map = map_events(events, [turn("first", "m1"), turn("second", "m2")])

    assert kept(turn_map, 7) == [7, 8, 9]
    for sequence in (1, 3, 5):
        with pytest.raises(HTTPException) as refusal:
            turn_map.turns_through(through(sequence), running=False)
        assert refusal.value.status_code == 409
        assert "never took" in refusal.value.detail


def test_a_message_no_prompt_matches_goes_with_what_follows_it() -> None:
    events = [
        said(1, "first"),
        reply(2, "m1"),
        done(3),
        said(4, "/status"),
        said(5, "second"),
        reply(6, "m2"),
    ]

    turn_map = map_events(events, [turn("first", "m1"), turn("second", "m2")])

    assert kept(turn_map, 1) == [1, 2, 3]


def test_what_followed_a_turns_end_goes_with_the_next_turn() -> None:
    events = [
        said(1, "first"),
        reply(2, "m1"),
        done(3),
        note(4, "Background task completed"),
        reply(5, "m2"),
    ]

    turn_map = map_events(events, [turn("first", "m1"), turn("", "m2")])

    assert kept(turn_map, 1) == [1, 2, 3]


def test_the_running_turn_is_refused_and_earlier_ones_are_not() -> None:
    turn_map = map_events(
        _two_turns(), [turn("first", "t1", "m1"), turn("second", "m2")]
    )

    assert kept(turn_map, 2, running=True) == [1, 2, 3, 4, 5, 6]
    with pytest.raises(HTTPException) as refusal:
        turn_map.turns_through(through(7), running=True)
    assert "still running" in refusal.value.detail
    assert "second" in refusal.value.detail


def test_events_the_agents_conversation_lacks_are_refused() -> None:
    events = [
        said(1, "cleared away"),
        reply(2, "gone"),
        said(3, "first"),
        reply(4, "m1"),
    ]

    turn_map = map_events(events, [turn("first", "m1")])

    assert placed(turn_map) == [BEFORE, BEFORE, 0, 0]
    with pytest.raises(HTTPException) as refusal:
        turn_map.turns_through(through(1), running=False)
    assert "does not hold" in refusal.value.detail
    with pytest.raises(HTTPException) as refusal:
        turn_map.turns_through(through(99), running=False)
    assert "no event 99" in refusal.value.detail
    # What preceded the conversation stays on the page.
    assert kept(turn_map, 3) == [1, 2, 3, 4]


def test_a_compaction_note_and_its_command_are_their_own_turn() -> None:
    events = [
        said(1, "first"),
        reply(2, "m1"),
        done(3),
        said(4, "/compact keep the tests"),
        _event(5, EventKind.SYSTEM_NOTE, "Context compacted · 10 tokens", seconds=30),
        said(6, "second"),
        reply(7, "m2"),
    ]
    turns = [
        turn("first", "m1"),
        AgentTurn(
            prompts=("/compact keep the tests",),
            compaction=True,
            at=_START + timedelta(seconds=29),
        ),
        turn("second", "m2"),
    ]

    turn_map = map_events(events, turns, compaction=_COMPACTION)

    assert placed(turn_map) == [0, 0, 0, 1, 1, 2, 2]
    # A cut before the compaction has neither its command nor its note.
    assert kept(turn_map, 1) == [1, 2, 3]
    assert kept(turn_map, 4) == [1, 2, 3, 4, 5]


def test_each_note_takes_the_compaction_nearest_in_time() -> None:
    events = [
        said(1, "/compact"),
        _event(2, EventKind.SYSTEM_NOTE, "Context compacted", seconds=10),
        said(3, "between"),
        reply(4, "m1"),
        said(5, "/compact"),
        _event(6, EventKind.SYSTEM_NOTE, "Context compacted", seconds=5000),
    ]
    turns = [
        AgentTurn(compaction=True, at=_START + timedelta(seconds=9)),
        turn("between", "m1"),
        AgentTurn(compaction=True, at=_START + timedelta(seconds=4999)),
    ]

    turn_map = map_events(events, turns, compaction=_COMPACTION)

    assert placed(turn_map) == [0, 0, 1, 1, 2, 2]
    assert kept(turn_map, 3) == [1, 2, 3, 4]


def test_an_automatic_compaction_inside_a_turn_stays_in_it() -> None:
    events = [
        said(1, "long job"),
        call(2, "t1"),
        result(3, "t1"),
        note(4, "Context compacted"),
        reply(5, "m1"),
        done(6),
        said(7, "second"),
        reply(8, "m2"),
    ]
    turns = [turn("long job", "t1", "m1"), turn("second", "m2")]

    turn_map = map_events(events, turns, compaction=_COMPACTION)

    assert kept(turn_map, 5) == [1, 2, 3, 4, 5, 6]


def test_the_kept_tail_is_the_span_of_its_ids_and_the_message_that_opened_it() -> None:
    events = [
        said(1, "first"),
        reply(2, "m1"),
        said(3, "second"),
        call(4, "t2"),
        result(5, "t2"),
        reply(6, "m2"),
    ]
    turn_map = map_events(events, [turn("first", "m1"), turn("second", "t2", "m2")])

    def tail(*ids: str, prompts: tuple[str, ...] = ()) -> list[int]:
        compaction = CompactionPoint(1, frozenset(ids), prompts)
        return sorted(turn_map.sequences(turn_map.kept_tail(compaction)))

    assert tail("t2", "m2", prompts=("second",)) == [3, 4, 5, 6]
    assert tail("m2") == [6]
    assert tail("nowhere") == []


def test_the_message_that_opened_a_turn_names_a_cut() -> None:
    turn_map = map_events(
        _two_turns(), [turn("first", "t1", "m1"), turn("second", "m2")]
    )

    cut_turn = turn_map.turns_through(through(5), running=False)
    positions = turn_map.through(cut_turn)

    assert turn_map.opening_message(cut_turn, positions) == "first"


def cut_before(turn_map: TurnMap, sequence: int, *, running: bool = False) -> list[int]:
    turn = turn_map.turns_through(before(sequence), running=running)
    return sorted(turn_map.sequences(turn_map.through(turn)))


def test_a_cut_before_a_message_leaves_its_turn_out() -> None:
    turn_map = map_events(
        _two_turns(), [turn("first", "t1", "m1"), turn("second", "m2")]
    )

    assert cut_before(turn_map, 7) == kept(turn_map, 2)
    # A running turn is no bar: the cut leaves it out.
    assert cut_before(turn_map, 7, running=True) == kept(turn_map, 2)
    # Nothing comes before the first turn.
    assert turn_map.turns_through(before(2), running=False) == -1
    assert turn_map.through(-1) == []
    # What the session's page shows from before the conversation is apart from it.
    assert sorted(turn_map.sequences(turn_map.before_first_turn())) == [1]


def test_a_fork_that_starts_at_a_message_cannot_end_at_the_compaction() -> None:
    turn_map = map_events(
        _two_turns(), [turn("first", "t1", "m1"), turn("second", "m2")]
    )

    with pytest.raises(HTTPException) as excinfo:
        plan_turns(
            turn_map,
            ForkFromMessage(kind="message", sequence=2),
            ForkAtCompaction(kind="compaction"),
            compaction=CompactionPoint(1),
            compacted=[1],
            running=False,
        )

    assert "cannot end at the compaction" in excinfo.value.detail


def test_a_cut_before_a_message_sent_mid_turn_keeps_the_turn_it_was_sent_in() -> None:
    events = [
        said(1, "first"),
        call(2, "t1"),
        said(3, "second"),
        result(4, "t1"),
        reply(5, "m1"),
        done(6),
        reply(7, "m2"),
        done(8),
    ]

    turn_map = map_events(events, [turn("first", "t1", "m1"), turn("second", "m2")])

    assert cut_before(turn_map, 3) == [1, 2, 4, 5, 6]


def _compacted_events() -> list[EventRecord]:
    """A turn, a manual compaction, then two more turns."""
    return [
        said(1, "first"),
        reply(2, "m1"),
        said(3, "/compact"),
        _event(4, EventKind.SYSTEM_NOTE, "Context compacted", seconds=30),
        said(5, "second"),
        reply(6, "m2"),
        said(7, "third"),
        reply(8, "m3"),
    ]


_COMPACTED_TURNS = [
    turn("first", "m1"),
    AgentTurn(
        prompts=("/compact",), compaction=True, at=_START + timedelta(seconds=29)
    ),
    turn("second", "m2"),
    turn("third", "m3"),
]


def _sequences(turn_map: TurnMap, positions: list[int]) -> list[int]:
    return sorted(turn_map.sequences(positions))


def test_a_fork_from_a_compaction_takes_what_it_kept_and_what_followed() -> None:
    turn_map = map_events(_compacted_events(), _COMPACTED_TURNS, compaction=_COMPACTION)
    point = CompactionPoint(1, frozenset({"m1"}), ("first",))

    assert _sequences(turn_map, turn_map.from_compaction(point)) == [
        1,
        2,
        5,
        6,
        7,
        8,
    ]
    ended = turn_map.from_compaction(point, end_turn=2)
    assert _sequences(turn_map, ended) == [1, 2, 5, 6]
    with pytest.raises(HTTPException) as excinfo:
        turn_map.from_compaction(point, end_turn=0)
    assert "came after" in excinfo.value.detail


def test_a_fork_ending_at_a_compaction_takes_what_came_before() -> None:
    turn_map = map_events(_compacted_events(), _COMPACTED_TURNS, compaction=_COMPACTION)

    before_it = turn_map.until_compaction(CompactionPoint(1))

    assert _sequences(turn_map, before_it) == [1, 2, 3, 4]


def test_a_compaction_inside_a_turn_splits_it() -> None:
    events = [
        said(1, "long job"),
        call(2, "t1"),
        result(3, "t1"),
        note(4, "Context compacted"),
        reply(5, "m1"),
        done(6),
        said(7, "second"),
        reply(8, "m2"),
    ]
    turns = [turn("long job", "t1", "m1"), turn("second", "m2")]
    turn_map = map_events(events, turns, compaction=_COMPACTION)
    point = CompactionPoint(0, after=frozenset({"m1"}))

    assert _sequences(turn_map, turn_map.from_compaction(point)) == [
        5,
        6,
        7,
        8,
    ]
    assert _sequences(turn_map, turn_map.until_compaction(point)) == [
        1,
        2,
        3,
        4,
    ]


def test_a_cut_drops_the_exit_at_its_end_and_keeps_one_inside_it() -> None:
    exited = {"status": "exited"}
    events = [
        said(1, "first"),
        reply(2, "a1"),
        note(3, "exited", **exited),
        said(4, "second"),
        reply(5, "a2"),
        done(6),
        note(7, "exited", **exited),
    ]
    turn_map = map_events(events, [turn("first", "a1"), turn("second", "a2")])

    assert turn_map.sequences(turn_map.through(1)) == {1, 2, 3, 4, 5, 6}
    assert turn_map.sequences(turn_map.between(1, 1)) == {4, 5, 6}
    compaction = CompactionPoint(0)
    assert turn_map.sequences(turn_map.from_compaction(compaction)) == {
        4,
        5,
        6,
    }


def test_a_noted_compaction_ends_a_fork_only_where_it_ended_its_turn() -> None:
    noted = "Context compacted"
    before_it = [said(1, "first"), reply(2, "a1"), note(3, noted)]

    at = before_it[2].ts
    assert noted_compaction([said(1, "first")], noted) is None
    for events in (before_it, [*before_it, said(4, "second")]):
        assert noted_compaction(events, noted) == ForkCompactionOption(at=at)
    # The turn went on after it.
    assert noted_compaction([*before_it, call(4, "t1")], noted) == (
        ForkCompactionOption(at=at, ends=False)
    )


def test_a_fork_of_a_compaction_fork_knows_when_it_was_compacted() -> None:
    at = _START + timedelta(hours=1)
    origin = note(1, "Forked from “A”", compacted_at=at.isoformat())

    # It holds no turn that ends there.
    assert noted_compaction([origin, said(2, "first")], "Context compacted") == (
        ForkCompactionOption(at=at, ends=False)
    )


@pytest.mark.parametrize(
    ("status", "awaiting_answer", "running"),
    [
        (SessionStatus.RUNNING, False, True),
        (SessionStatus.WAITING_INPUT, False, True),
        (SessionStatus.WAITING_INPUT, True, False),
        (SessionStatus.IDLE, False, False),
    ],
)
def test_a_turn_waiting_on_an_approval_runs_and_one_that_asked_has_ended(
    status: SessionStatus, awaiting_answer: bool, running: bool
) -> None:
    session: Any = SimpleNamespace(status=status, awaiting_answer=awaiting_answer)

    assert turn_running(session) is running


def test_an_automatic_compactions_note_is_not_given_to_a_later_compaction() -> None:
    events = [
        said(1, "first"),
        reply(2, "m1"),
        done(3),
        said(4, "second"),
        reply(5, "m2a"),
        note(6, "Context compacted (auto)"),
        reply(7, "m2b"),
        done(8),
        said(9, "/compact"),
        note(10, "Context compacted (manual)", status="idle"),
    ]
    turns = [
        turn("first", "m1"),
        turn("second", "m2a", "m2b"),
        AgentTurn(
            prompts=("/compact",),
            compaction=True,
            at=_START + timedelta(seconds=10),
        ),
    ]

    turn_map = map_events(events, turns, compaction=_COMPACTION)

    assert placed(turn_map) == [0, 0, 0, 1, 1, 1, 1, 1, 2, 2]


def test_a_late_event_of_an_ended_turn_moves_nothing_after_it() -> None:
    events = [
        said(1, "spawn a helper"),
        reply(2, "a0"),
        said(3, "continue"),
        reply(4, "a1"),
        said(5, "continue"),
        reply(6, "a2"),
        _event(7, EventKind.AGENT_OUTPUT, "helper report", turn_id="T0"),
        note(8, "a note"),
    ]
    turns = [
        turn("spawn a helper", "T0", "a0"),
        turn("continue", "a1"),
        turn("continue", "a2"),
    ]

    turn_map = map_events(events, turns)

    assert placed(turn_map) == [0, 0, 1, 1, 2, 2, 0, 2]
    assert turn_map.queued == frozenset()


def test_a_refused_held_command_takes_back_no_message() -> None:
    events = [
        said(1, "first"),
        reply(2, "m1"),
        done(3),
        note(4, "Command not run: this session has no shell commands (`ls`)"),
    ]

    turn_map = map_events(events, [turn("first", "m1")])

    assert turn_map.never_taken == frozenset()


def test_the_kept_tail_is_found_by_the_agents_own_keys() -> None:
    # An OpenCode reply's item id is its message's, with the part behind it.
    events = [said(1, "first"), reply(2, "m1:text:0")]
    turn_map = map_events(events, [turn("first", "m1")], keys_of=opencode_keys)

    tail = turn_map.kept_tail(CompactionPoint(0, frozenset({"m1"}), ("first",)))

    assert sorted(turn_map.sequences(tail)) == [1, 2]


def _cleared() -> list[EventRecord]:
    """Two messages, then a ``/clear`` and what the record read does not hold."""
    return [
        said(2, "first"),
        reply(3, "m1"),
        done(4),
        said(5, "/clear"),
        said(6, "second"),
        reply(7, "x9"),
        done(8),
    ]


@pytest.mark.parametrize("end", [through(6), before(6), through(7), before(5)])
def test_what_follows_the_last_event_placed_is_not_in_the_conversation(
    end: ForkThrough | ForkBefore,
) -> None:
    turn_map = map_events(_cleared(), [turn("first", "m1")])

    with pytest.raises(HTTPException) as excinfo:
        turn_map.turns_through(end, running=False)

    assert "does not hold" in excinfo.value.detail


def test_a_fork_takes_nothing_the_conversation_does_not_hold() -> None:
    turn_map = map_events(_cleared(), [turn("first", "m1")])

    # A held end, and a held start that runs to now.
    assert kept(turn_map, 3) == [2, 3, 4]
    plan = plan_turns(
        turn_map,
        ForkFromMessage(kind="message", sequence=2),
        None,
        compaction=None,
        compacted=[],
        running=False,
    ).plan
    assert sorted(plan.sequences) == [2, 3, 4]
    with pytest.raises(HTTPException) as excinfo:
        turn_map.turn_from(6, end_turn=0, compacted=[], running=False)
    assert "does not hold" in excinfo.value.detail


def test_what_a_running_turn_has_not_written_is_refused_as_running() -> None:
    events = [said(2, "first"), reply(3, "m1"), done(4), said(5, "second")]
    turn_map = map_events(events, [turn("first", "m1")])

    for refused_end in (through(5), before(5)):
        with pytest.raises(HTTPException) as excinfo:
            turn_map.turns_through(refused_end, running=True)
        assert "still running" in excinfo.value.detail


def test_what_came_before_the_conversation_is_left_out_unless_it_was_given() -> None:
    events = [said(2, "old"), reply(3, "g1"), said(5, "new"), reply(6, "m1")]
    turns = [turn("new", "m1")]

    cleared = map_events(events, turns, conversation_from=4)
    assert kept(cleared, 6) == [5, 6]
    with pytest.raises(HTTPException):
        cleared.turns_through(through(2), running=False)

    given = map_events(events, turns, conversation_from=4, carried=True)
    assert kept(given, 6) == [2, 3, 5, 6]
    # A thread that was given everything and has said nothing yet keeps it all.
    silent = map_events(events[:2], [], conversation_from=4, carried=True)
    assert sorted(silent.sequences(silent.before_first_turn())) == [2, 3]


def test_messages_alike_take_their_turns_in_the_order_sent() -> None:
    events = [
        said(1, "start"),
        reply(2, "k0"),
        done(3),
        said(4, "go on"),
        said(5, "go on"),
        reply(6, "k1"),
        done(7),
        reply(8, "k2"),
        done(9),
    ]
    turns = [turn("start", "k0"), turn("go on", "k1"), turn("go on", "k2")]

    turn_map = map_events(events, turns)

    assert (placed(turn_map)[3], placed(turn_map)[4]) == (1, 2)
    assert turn_map.queued == {4}
    assert kept(turn_map, 4) == [1, 2, 3, 4, 6, 7]


def _page_from_a_compaction() -> tuple[list[EventRecord], list[AgentTurn]]:
    """A fork's page that starts at a compaction: its notes, what the compaction
    kept, and what followed; and the turns its record holds."""
    events = [
        note(1, "Forked from “A”", kept_through=4),
        note(2, "The summary."),
        said(3, "second"),
        reply(4, "m2"),
        done(5),
        said(6, "after"),
        reply(7, "m3"),
    ]
    turns = [
        turn("first", "m1"),
        turn("second", "m2"),
        AgentTurn(keys=frozenset({"c1"}), compaction=True),
        turn("after", "m3"),
    ]
    return events, turns


@pytest.mark.parametrize("end", [through(3), before(3), through(4)])
def test_no_fork_ends_before_the_compaction_a_page_starts_at(
    end: ForkThrough | ForkBefore,
) -> None:
    turn_map = map_events(*_page_from_a_compaction())

    with pytest.raises(HTTPException) as excinfo:
        turn_map.turns_through(end, running=False)

    assert "from before the compaction this session starts at" in excinfo.value.detail


def test_a_fork_can_be_cut_after_the_compaction_its_page_starts_at() -> None:
    turn_map = map_events(*_page_from_a_compaction())
    compaction = CompactionPoint(2)

    def made(end: ForkThrough | ForkBefore) -> list[int]:
        return sorted(
            plan_turns(
                turn_map,
                None,
                end,
                compaction=compaction,
                compacted=[2],
                running=False,
            ).plan.sequences
        )

    assert made(before(6)) == [1, 2, 3, 4, 5]
    assert made(through(6)) == [1, 2, 3, 4, 5, 6, 7]
    with pytest.raises(HTTPException) as excinfo:
        turn_map.turn_from(3, end_turn=3, compacted=[2], running=False)
    assert "from before the compaction" in excinfo.value.detail


def test_a_fork_cannot_end_before_that_compaction_by_way_of_a_later_message() -> None:
    # A message that joined the turn an automatic compaction ran in.
    events = [
        note(1, "Forked from “A”", kept_through=2),
        said(2, "second"),
        reply(3, "after"),
        said(4, "also"),
        reply(5, "later"),
    ]
    turns = [
        turn("first", "m1"),
        AgentTurn(keys=frozenset({"after", "later"}), prompts=("second", "also")),
    ]
    turn_map = map_events(events, turns)

    with pytest.raises(HTTPException) as excinfo:
        plan_turns(
            turn_map,
            None,
            before(4),
            compaction=CompactionPoint(1, after=frozenset({"after"})),
            compacted=[1],
            running=False,
        )

    assert "end before the compaction" in excinfo.value.detail


@pytest.mark.parametrize(
    ("compaction", "kept_through", "keeps_more"),
    [
        # The page shows what was kept.
        (CompactionPoint(1, frozenset({"m1"}), ("first",)), 3, False),
        # Messages kept that no event on the page holds.
        (CompactionPoint(1, frozenset({"gone"})), None, True),
        (CompactionPoint(1, frozenset({"m1"}), ("first", "unseen")), 3, True),
        (CompactionPoint(1), None, False),
    ],
)
def test_a_fork_from_a_compaction_says_what_it_kept_that_the_page_lacks(
    compaction: CompactionPoint, kept_through: int | None, keeps_more: bool
) -> None:
    events = [said(2, "first"), reply(3, "m1"), done(4), said(5, "next")]
    turn_map = map_events(
        events,
        [turn("first", "m1"), AgentTurn(compaction=True), turn("next")],
    )

    plan = plan_turns(
        turn_map,
        ForkFromCompaction(kind="compaction"),
        None,
        compaction=compaction,
        compacted=[1],
        running=False,
    ).plan

    assert (plan.kept_through, plan.keeps_more) == (kept_through, keeps_more)


@pytest.mark.parametrize(
    ("method", "meanwhile"),
    [
        (FORK_SUMMARY_METHOD, False),
        (FORK_SUMMARY_METHOD, True),
        (FORK_FAILED_METHOD, False),
    ],
)
def test_what_a_new_summary_came_to_stays_with_a_cut_at_its_compaction(
    method: str, meanwhile: bool
) -> None:
    """It is noted once it is read: after the compaction's turn has ended, and at
    times after a message sent meanwhile."""
    events = [
        note(1, "Forked from “A”"),
        said(2, "/compact"),
        note(3, "Context compacted", status="idle"),
        done(4),
        *([said(5, "meanwhile")] if meanwhile else []),
        note(6, "What it came to", method=method),
        *([] if meanwhile else [said(7, "after")]),
        reply(8, "m1"),
    ]
    turns = [
        turn("first"),
        AgentTurn(keys=frozenset({"c1"}), compaction=True, at=_START),
        turn("meanwhile" if meanwhile else "after", "m1"),
    ]
    turn_map = map_events(events, turns, compaction=_COMPACTION)

    sent = 5 if meanwhile else 7
    cut = turn_map.turns_through(before(sent), running=False)

    assert sorted(turn_map.sequences(turn_map.through(cut))) == [1, 2, 3, 4, 6]


def test_a_message_sent_again_and_never_recorded_is_not_the_recorded_one() -> None:
    events = [said(1, "go on"), reply(2, "m1"), done(3), said(4, "go on")]
    turn_map = map_events(events, [turn("go on", "m1")])

    assert kept(turn_map, 1) == [1, 2, 3]
    with pytest.raises(HTTPException) as excinfo:
        turn_map.turns_through(through(4), running=False)
    assert "does not hold" in excinfo.value.detail


@pytest.mark.parametrize(
    "card",
    [
        _event(3, EventKind.TOOL_RESULT, "todos", item_id="own", item_type="todo_list"),
        _event(
            3,
            EventKind.TOOL_CALL,
            "Need your input",
            item_id="form",
            interaction={"kind": "question"},
        ),
    ],
)
def test_a_card_with_an_id_of_its_own_stays_with_its_turn(card: EventRecord) -> None:
    events = [said(1, "ask me"), reply(2, "m1"), card, done(4)]
    turn_map = map_events(events, [turn("ask me", "m1")])

    assert kept(turn_map, 1) == [1, 2, 3, 4]


def test_a_message_sent_before_a_new_conversation_was_followed_is_in_it() -> None:
    events = [
        said(1, "old"),
        reply(2, "g1"),
        done(3),
        said(4, "/clear"),
        said(5, "new task"),
        reply(6, "m1"),
        done(7),
    ]

    turn_map = map_events(events, [turn("new task", "m1")], conversation_from=6)

    assert kept(turn_map, 6) == [5, 6, 7]


@pytest.mark.parametrize(
    ("sequence", "why"), [(6, "still running"), (2, "does not hold")]
)
def test_a_start_while_a_turn_runs_says_why_it_is_refused(
    sequence: int, why: str
) -> None:
    events = [
        said(2, "old"),
        said(3, "held"),
        reply(4, "m1"),
        done(5),
        said(6, "unwritten"),
    ]
    turn_map = map_events(events, [turn("held", "m1")], conversation_from=3)

    with pytest.raises(HTTPException) as excinfo:
        plan_turns(
            turn_map,
            ForkFromMessage(kind="message", sequence=sequence),
            None,
            compaction=None,
            compacted=[],
            running=True,
        )

    assert why in excinfo.value.detail


def test_a_turn_that_is_noted_as_ended_twice_pushes_no_later_message_on() -> None:
    """A hook that sends a turn on has it noted as ended each time it rests."""
    events = [
        said(1, "first"),
        reply(2, "m1"),
        done(3),
        reply(4, "m1b"),
        done(5),
        said(6, "second"),
        done(7),
        said(8, "third"),
        reply(9, "m3"),
        done(10),
    ]
    turns = [turn("first", "m1", "m1b"), turn("second"), turn("third", "m3")]

    assert placed(map_events(events, turns)) == [0, 0, 0, 0, 0, 1, 1, 2, 2, 2]


def test_a_cut_keeps_the_reply_of_a_turn_whose_follow_up_was_sent_ahead() -> None:
    """A follow-up sent before the turn is noted as ended takes that note into its
    own turn, so the turn it opens seems to hold the end of the one before."""
    events = [
        said(1, "first"),
        reply(2, "m1"),
        said(3, "second"),
        done(4),
        reply(5, "m2"),
        said(6, "third"),
        done(7),
        reply(8, "m3"),
        done(9),
    ]
    turns = [turn("first", "m1"), turn("second", "m2"), turn("third", "m3")]
    turn_map = map_events(events, turns)

    # The reply stays, and the follow-up does not come with it.
    assert kept(turn_map, 3) == [1, 2, 3, 4, 5]
    assert kept(turn_map, 1) == [1, 2]
    cut = turn_map.turns_through(before(6), running=False)
    assert sorted(turn_map.sequences(turn_map.through(cut))) == [1, 2, 3, 4, 5]


def test_output_with_no_id_does_not_reach_past_a_turns_end() -> None:
    """A subagent's own lines can follow the note that ends the turn."""
    events = [
        said(1, "first"),
        call(2, "task"),
        result(3, "task"),
        reply(4, "m1"),
        done(5),
        call(6, "inner"),
        result(7, "inner"),
        reply(8, "inner-reply"),
        said(9, "second"),
        reply(10, "m2"),
        done(11),
    ]
    turns = [turn("first", "task", "m1"), turn("second", "m2")]

    assert kept(map_events(events, turns), 1) == [1, 2, 3, 4, 5]


@pytest.mark.parametrize(
    "order",
    [
        "first m1 second done m1b done m2",  # sent before the turn first rests
        "first m1 done second m1b done m2",  # while it rests
        "first m1 done m1b second done m2",  # once it has said more
    ],
)
def test_a_cut_keeps_what_a_turn_said_after_it_was_sent_on(order: str) -> None:
    """A hook sends the turn on, whenever the follow-up was sent."""
    words = order.split()
    events = [
        (
            done(sequence)
            if word == "done"
            else (
                said(sequence, word)
                if word in ("first", "second")
                else reply(sequence, word)
            )
        )
        for sequence, word in enumerate(words, 1)
    ]
    turns = [turn("first", "m1", "m1b"), turn("second", "m2")]

    held = [words[sequence - 1] for sequence in kept(map_events(events, turns), 1)]

    assert [word for word in held if word != "done"] == ["first", "m1", "m1b"]


def test_a_copy_under_other_ids_keeps_its_last_reply() -> None:
    """Its events keep the ids they were made with, so only messages are placed."""
    events = [
        said(1, "first"),
        reply(2, "old-1"),
        done(3),
        said(4, "second"),
        reply(5, "old-2"),
        done(6),
    ]

    def turns(*second: str) -> list[AgentTurn]:
        return [
            AgentTurn(prompts=("first",), replies=frozenset({"new-1"})),
            AgentTurn(prompts=("second",), replies=frozenset(second)),
        ]

    turn_map = map_events(events, turns("new-2"))

    assert kept(turn_map, 4) == kept(turn_map, 5) == [1, 2, 3, 4, 5, 6]
    assert kept(turn_map, 1) == [1, 2, 3]
    # A reply that was cut off, and that the agent does not hold, stays out, and
    # so does what follows a message it does not hold.
    assert kept(map_events(events, turns()), 4) == [1, 2, 3, 4]
    cleared = [*events[:5], said(6, "/clear"), done(7)]
    assert kept(map_events(cleared, turns("new-2")), 4) == [1, 2, 3, 4]
    # What followed a turn's end note is not the turn's.
    posted = [*events[:3], reply(4, "posted"), said(5, "second"), done(6)]
    assert kept(map_events(posted, turns("new-2")), 1) == [1, 2, 3]


@pytest.mark.parametrize("kept_through", [2, None])
@pytest.mark.parametrize(
    ("conversation_from", "carried", "floored"),
    [(None, False, True), (3, False, False), (3, True, True)],
)
def test_the_floor_stands_only_on_the_conversation_the_page_started_with(
    kept_through: int | None,
    conversation_from: int | None,
    carried: bool,
    floored: bool,
) -> None:
    """A /clear, then a later compaction, leaves what came between to be cut."""
    origin: dict[str, Any] = {"compacted_at": _START.isoformat()}
    if kept_through is not None:
        origin["kept_through"] = kept_through
    events = [
        note(1, "Forked from “A”", **origin),
        reply(2, "kept"),
        said(3, "new"),
        reply(4, "r1"),
        said(5, "more"),
        reply(6, "r2"),
    ]
    turns = [turn("new", "r1"), AgentTurn(frozenset({"r2"}), ("more",), at=_START)]
    turn_map = map_events(
        events, turns, conversation_from=conversation_from, carried=carried
    )

    assert turn_map.floor_turn([1]) == (1 if floored else None)


def test_a_fork_of_a_compaction_fork_cannot_end_before_the_compaction() -> None:
    """Where the compaction kept nothing on the page, the origin note says when it
    ran."""
    ran = _START + timedelta(seconds=30)
    events = [
        note(1, "Forked from “A”", compacted_at=ran.isoformat()),
        reply(2, "m3"),
        said(3, "fourth"),
        reply(4, "m4"),
        said(5, "fifth"),
        reply(6, "m5"),
    ]
    # One compaction before the one the page starts at, and one since.
    turns = [
        AgentTurn(frozenset({"m1"}), ("first",), at=ran - timedelta(seconds=20)),
        turn("second", "m2"),
        AgentTurn(frozenset({"m3", "m4"}), ("third", "fourth"), at=ran),
        AgentTurn(frozenset({"m5"}), ("fifth",), at=ran + timedelta(seconds=20)),
    ]
    turn_map = map_events(events, turns)

    def ending_before(sequence: int) -> int | None:
        return plan_turns(
            turn_map,
            None,
            before(sequence),
            compaction=None,
            compacted=[0, 2, 3],
            running=False,
        ).last

    assert ending_before(5) == 2
    with pytest.raises(HTTPException) as excinfo:
        ending_before(3)
    assert "before the compaction this session starts at" in excinfo.value.detail
