"""Which of a session's events belong to which turn of its agent's conversation.

A fork cuts between turns, and the events its page shows stop where the agent's
conversation does. Each agent reads its own record into ``AgentTurn``s; this
module places the session's events among them and names the events a cut keeps.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from fastapi import HTTPException, status

from waypoint.attachments import without_listing
from waypoint.backends.base import ForkPlan
from waypoint.backends.events import INTERACTION_METADATA_KEY, USER_SHELL_SENT_KEY
from waypoint.events import (
    FORK_COMPACTED_AT_KEY,
    FORK_FAILED_METHOD,
    FORK_KEPT_THROUGH_KEY,
    FORK_SUMMARY_METHOD,
    NOT_DELIVERED_KEY,
    USER_SHELL_REFUSED_KEY,
    is_todo_list_event,
)
from waypoint.schemas import (
    EventKind,
    EventRecord,
    ForkAtCompaction,
    ForkBefore,
    ForkCompactionOption,
    ForkEnd,
    ForkFromCompaction,
    ForkFromMessage,
    ForkThrough,
    SessionRecord,
    SessionStatus,
)

# The turn of an event that came before the agent's conversation.
BEFORE = -1
_RUNNING = frozenset(
    {SessionStatus.RUNNING, SessionStatus.STARTING, SessionStatus.WAITING_INPUT}
)
# A compaction's note is its own when it was written this close to it.
_COMPACTION_NOTE_SECONDS = 600.0
_EXCERPT_LENGTH = 60
# The events that are what was said and done in a conversation.
_SAID = frozenset(
    {
        EventKind.USER_INPUT,
        EventKind.AGENT_OUTPUT,
        EventKind.TOOL_CALL,
        EventKind.TOOL_RESULT,
    }
)
# Those of them that the agent produced.
_PRODUCED = _SAID - {EventKind.USER_INPUT}
# The notes of what a new summary came to, recorded after its turn ended.
_SUMMARY_OUTCOMES = frozenset({FORK_SUMMARY_METHOD, FORK_FAILED_METHOD})
# Starts the note older servers left on a message the agent did not take.
_NOT_DELIVERED_TEXT = "Message not delivered"


@dataclass(frozen=True)
class AgentTurn:
    """One turn of an agent's conversation."""

    # Ids its events carry: message, tool use, item or turn ids.
    keys: frozenset[str] = frozenset()
    # The prompts that opened or joined it, as the agent's record holds them.
    prompts: tuple[str, ...] = ()
    # A compaction run as a turn of its own.
    compaction: bool = False
    # When it began, or when its compaction ran.
    at: datetime | None = None
    # The ids of its replies, named by an agent whose copy of a conversation can
    # carry other ids than the events made of it.
    replies: frozenset[str] = frozenset()
    # What of the turn the agent is told of only later, such as a command's
    # result: the ids of its events, and the turn that tells it, one past the last
    # where none does. The human's ``!`` message in the turn goes with them.
    told_later: frozenset[str] = frozenset()
    told_in: int | None = None


# Whether a message the human sent is the one an agent's record holds as a prompt.
PromptMatcher = Callable[[str, str], bool]
EventKeys = Callable[[EventRecord], Iterable[str]]


def same_prompt(text: str, prompt: str) -> bool:
    return text.strip() == without_listing(prompt).strip()


def event_keys(event: EventRecord) -> Iterable[str]:
    for name in ("item_id", "tool_use_id", "turn_id"):
        if isinstance(value := event.metadata.get(name), str) and value:
            yield value


def excerpt(text: str) -> str:
    """The first words of a message, on one line."""
    line = " ".join(text.split())
    if len(line) <= _EXCERPT_LENGTH:
        return line
    return f"{line[: _EXCERPT_LENGTH - 1].rstrip()}…"


@dataclass(frozen=True)
class CompactionCommand:
    command: str
    note: str


@dataclass(frozen=True)
class CompactionPoint:
    """An agent's compaction, among its turns."""

    turn: int
    # The ids of the events it kept word for word.
    kept: frozenset[str] = frozenset()
    # The prompts among them.
    kept_prompts: tuple[str, ...] = ()
    # The ids of what its turn holds after it.
    after: frozenset[str] = frozenset()
    at: datetime | None = None
    summary: str | None = None


@dataclass(frozen=True)
class TurnMap:
    """A session's events placed among its agent's turns, by position."""

    events: Sequence[EventRecord]
    turns: Sequence[int]
    # Messages the agent never took, and their notes.
    never_taken: frozenset[int]
    # Messages sent during one turn and taken in a later one.
    queued: frozenset[int]
    last_turn: int
    # The ids an event is placed by.
    keys_of: EventKeys = event_keys
    matches: PromptMatcher = same_prompt
    # Events the agent's conversation does not hold.
    unheld: frozenset[int] = frozenset()
    # Where those after the last one it places begin, which a running turn may
    # not have written yet.
    unwritten: int | None = None
    # The sequence up to which the session's page starts at a compaction.
    kept_through: int | None = None
    # Whether the conversation was given what stands before its first turn.
    carries_over: bool = False
    # The events placed before any message was, so not by a message or a neighbour.
    keyed: frozenset[int] = frozenset()
    # The turn that first tells the agent of an event, where not the event's own.
    told_in: Mapping[int, int] = field(default_factory=dict)
    # When each turn began, and when the compaction ran that the session's page
    # starts at, by the agent's clock.
    began: Sequence[datetime | None] = ()
    compacted_at: datetime | None = None

    def index_of(self, sequence: int) -> int | None:
        for index, event in enumerate(self.events):
            if event.sequence == sequence:
                return index
        return None

    def turns_through(self, end: ForkThrough | ForkBefore, *, running: bool) -> int:
        """The last turn a fork ending at ``end`` keeps, ``-1`` when it keeps
        none. Raises a 409 naming the event when it cannot end there."""
        turn = self._taken_turn(end.sequence, running=running)
        if isinstance(end, ForkBefore):
            return turn - 1
        if running and turn == self.last_turn:
            raise self._still_running(end.sequence)
        return turn

    def turn_from(
        self,
        sequence: int,
        *,
        end_turn: int,
        compacted: Iterable[int],
        running: bool,
    ) -> int:
        """The turn a fork starting at ``sequence`` starts with, for one that ends
        with ``end_turn`` over a conversation compacted in the turns
        ``compacted``. Raises a 409 naming the event when it cannot start there."""
        turn = self._taken_turn(sequence, running=running)
        if turn > end_turn:
            raise refused(
                f"the fork would end before {self._named(sequence)}, where it starts"
            )
        if any(turn <= at <= end_turn for at in compacted):
            raise refused(
                f"a compaction since {self._named(sequence)} already summarizes what "
                "a fork starting there would leave out"
            )
        return turn

    def between(self, first: int, last: int) -> list[int]:
        """The positions of the events of the turns ``first`` to ``last``."""
        return [
            position for position in self.through(last) if self.turns[position] >= first
        ]

    def ends_at(self, turn: int | None, compaction: CompactionPoint | None) -> bool:
        """Whether ending with ``turn`` ends with ``compaction``: the turn it ends."""
        return (
            compaction is not None and turn == compaction.turn and not compaction.after
        )

    def through(self, turn: int) -> list[int]:
        """The positions of the events up to and including ``turn``."""
        return [] if turn < 0 else self._without_exit(self._up_to(turn))

    def floor_turn(self, compacted: Iterable[int]) -> int | None:
        """The turn of the compaction the session's page starts at: no fork ends
        before it."""
        if self.kept_through is not None:
            index = self.index_of(self.kept_through)
            kept = BEFORE if index is None else self.turns[index]
            return min((turn for turn in compacted if turn >= kept), default=None)
        # Nothing it kept stands on the page: the last compaction begun by then.
        if (ran := self.compacted_at) is None:
            return None
        return max(
            (
                turn
                for turn in compacted
                if (began := self.began[turn]) is not None and began <= ran
            ),
            default=None,
        )

    def before_first_turn(self) -> list[int]:
        """The positions of the events that came before the first turn."""
        return self._without_exit(self._up_to(BEFORE))

    def until_compaction(self, compaction: CompactionPoint) -> list[int]:
        """The positions of the events before ``compaction``."""
        later = self._after(compaction)
        return [
            position
            for position in self._up_to(compaction.turn)
            if position not in later
        ]

    def from_compaction(
        self, compaction: CompactionPoint, *, end_turn: int | None = None
    ) -> list[int]:
        """The positions of what ``compaction`` kept word for word and of what
        followed it, up to and including ``end_turn``. Raises a 409 when the
        fork ends before the compaction."""
        if end_turn is not None and end_turn < compaction.turn:
            raise refused("the last compaction came after the point the fork ends at")
        later = self._after(compaction)
        if end_turn is not None:
            later &= set(self._up_to(end_turn))
        positions = sorted(later.union(self.kept_tail(compaction)))
        return self._without_exit(
            self.told_by(positions, self.last_turn if end_turn is None else end_turn)
        )

    def told_by(self, positions: Iterable[int], turn: int) -> list[int]:
        """The ``positions`` the conversation has heard of by the end of ``turn``."""
        return [position for position in positions if self._heard_in(position) <= turn]

    def _heard_in(self, position: int) -> int:
        return self.told_in.get(position, self.turns[position])

    def _without_exit(self, positions: list[int]) -> list[int]:
        """Drop the notes of the source's exit from the end: the fork's page is of
        a session that runs."""
        while positions and _exit_note(self.events[positions[-1]]):
            positions.pop()
        return positions

    def _after(self, compaction: CompactionPoint) -> set[int]:
        first = next(
            (
                position
                for position, turn in enumerate(self.turns)
                if turn == compaction.turn
                and compaction.after.intersection(self.keys_of(self.events[position]))
            ),
            None,
        )
        return {
            position
            for position, turn in enumerate(self.turns)
            if self._held(position)
            and (
                turn > compaction.turn
                or (turn == compaction.turn and first is not None and position >= first)
            )
        }

    def _named(self, sequence: int) -> str:
        index = self.index_of(sequence)
        text = "" if index is None else self.events[index].text
        return f"“{excerpt(text)}”" if text.strip() else f"{sequence}"

    def _held(self, position: int) -> bool:
        return position not in self.never_taken and position not in self.unheld

    def _still_running(self, sequence: int) -> HTTPException:
        return refused(
            f"the turn holding {self._named(sequence)} is still running; "
            "fork through an earlier one, or once it ends"
        )

    def _taken_turn(self, sequence: int, *, running: bool) -> int:
        index = self.index_of(sequence)
        if index is None:
            raise refused(f"the session has no event {sequence}")
        if index in self.never_taken:
            raise refused(f"the agent never took the message {self._named(sequence)}")
        if self.kept_through is not None and sequence <= self.kept_through:
            raise refused(
                f"{self._named(sequence)} is from before the compaction this session "
                "starts at"
            )
        turn = self.turns[index]
        if index in self.unheld:
            if running and self.unwritten is not None and index >= self.unwritten:
                raise self._still_running(sequence)
            turn = BEFORE
        if turn == BEFORE:
            raise refused(
                f"the agent's conversation does not hold {self._named(sequence)}"
            )
        return turn

    def _up_to(self, turn: int) -> list[int]:
        cut = next(
            (
                position
                for position, later in enumerate(self.turns)
                if later > turn and position not in self.queued
            ),
            len(self.events),
        )
        kept = [
            position
            for position in range(cut)
            if self._held(position) and self._heard_in(position) <= turn
        ]
        if cut < len(self.events):
            kept = self._until_turn_end(kept, turn)
        outcomes = [
            position
            for position, event in enumerate(self.events)
            if _summary_outcome(event)
            and self.turns[position] <= turn
            and self._held(position)
        ]
        return sorted({*kept, *outcomes})

    def _until_turn_end(self, kept: list[int], turn: int) -> list[int]:
        """Drop what followed the turn's end note: it belongs to the next turn."""
        own = [p for p in kept if self.turns[p] == turn]
        if not own:
            return kept
        # Looked for after the turn's last output that has an id in the agent's
        # record. The end note of the turn before is placed in this one where this
        # turn's message was sent ahead of it, and output with no such id can
        # follow this turn's own note.
        produced = [p for p in own if self.events[p].kind in _PRODUCED]
        named = [p for p in produced if p in self.keyed]
        start = named[-1] if named else (produced or own)[0]
        end = next(
            (p for p in reversed(kept) if p > start and _ends_turn(self.events[p])),
            None,
        )
        return kept if end is None else [p for p in kept if p <= end]

    def opening_message(self, turn: int, positions: Sequence[int]) -> str | None:
        for position in positions:
            event = self.events[position]
            if self.turns[position] == turn and event.kind == EventKind.USER_INPUT:
                return excerpt(event.text)
        return None

    def sequences(self, positions: Iterable[int]) -> frozenset[int]:
        return frozenset(self.events[position].sequence for position in positions)

    def kept_tail(self, compaction: CompactionPoint) -> list[int]:
        """The positions of what ``compaction`` kept word for word, the span of
        events its ids name from the message that opened it, and of what came
        before it that the agent was told of only afterwards."""
        late = [
            position
            for position, told in self.told_in.items()
            if self.turns[position] < compaction.turn <= told <= self.last_turn
            and self._held(position)
        ]
        named = [
            position
            for position, event in enumerate(self.events)
            if compaction.kept.intersection(self.keys_of(event))
        ]
        if not named:
            return sorted(late)
        first, last = named[0], named[-1]
        opener = next(
            (
                position
                for position in range(first - 1, -1, -1)
                if self.events[position].kind == EventKind.USER_INPUT
            ),
            None,
        )
        if opener is not None and any(
            self.matches(self.events[opener].text, prompt)
            for prompt in compaction.kept_prompts
        ):
            first = opener
        span = (position for position in range(first, last + 1) if self._held(position))
        return sorted({*late, *span})

    def keeps_more(self, compaction: CompactionPoint, shown: Sequence[int]) -> bool:
        """Whether ``compaction`` kept messages word for word that are not among
        the events at ``shown``."""
        said = [
            self.events[position].text
            for position in shown
            if self.events[position].kind == EventKind.USER_INPUT
        ]
        return (bool(compaction.kept) and not shown) or any(
            not any(self.matches(text, prompt) for text in said)
            for prompt in compaction.kept_prompts
        )


@dataclass(frozen=True)
class TurnPlan:
    """What a fork keeps, in its source's turns, for the agent to make its cut of."""

    # Without its cut, and without the summary of the compaction it may start at.
    plan: ForkPlan
    # The turn it starts with.
    first: int = 0
    # The last turn it keeps: ``None`` for all there are, ``BEFORE`` for none.
    last: int | None = None


def plan_turns(
    turn_map: TurnMap,
    start: ForkFromCompaction | ForkFromMessage | None,
    end: ForkEnd | None,
    *,
    compaction: CompactionPoint | None,
    compacted: Iterable[int],
    running: bool,
    cuts_inside_turns: bool = False,
) -> TurnPlan:
    """The turns and events a fork from ``start`` to ``end`` keeps.

    ``compaction`` is the conversation's last one, ``compacted`` the turns any ran
    in, and ``running`` whether its latest turn still runs. ``cuts_inside_turns``
    says the agent can end a fork part way through a turn. Raises a 409 naming the
    point that cannot be honoured.
    """
    if compaction is None and (
        isinstance(start, ForkFromCompaction) or isinstance(end, ForkAtCompaction)
    ):
        raise refused("the conversation has no compaction")
    if isinstance(start, ForkFromMessage) and isinstance(end, ForkAtCompaction):
        raise refused("a fork that starts at a message cannot end at the compaction")
    last: int | None = None
    positions: list[int] = []
    through_message: str | None = None
    floor = turn_map.floor_turn(compacted)
    if isinstance(end, ForkThrough | ForkBefore):
        last = turn_map.turns_through(end, running=running)
        if floor is not None and last < floor:
            raise refused(
                "the fork would end before the compaction this session starts at"
            )
        if last >= 0:
            positions = turn_map.through(last)
            through_message = turn_map.opening_message(last, positions)
        elif start is None:
            if not turn_map.carries_over:
                return TurnPlan(ForkPlan(kind="nothing"), last=BEFORE)
            positions = turn_map.before_first_turn()
    elif isinstance(end, ForkAtCompaction):
        assert compaction is not None
        if compaction.after and not cuts_inside_turns:
            raise refused(
                "the last compaction did not end its turn, so a fork cannot end with it"
            )
        last = compaction.turn
        positions = turn_map.until_compaction(compaction)
    if isinstance(start, ForkFromMessage):
        until = turn_map.last_turn if last is None else last
        first = turn_map.turn_from(
            start.sequence, end_turn=until, compacted=compacted, running=running
        )
        positions = turn_map.between(first, until)
        message_plan = ForkPlan(
            kind="message",
            sequences=turn_map.sequences(positions),
            from_message=turn_map.opening_message(first, positions),
            through_message=through_message,
        )
        return TurnPlan(message_plan, first=first, last=last)
    at_compaction = isinstance(end, ForkAtCompaction) or turn_map.ends_at(
        last, compaction
    )
    summary, compacted_at = None, None
    keeps_more, kept_through = False, None
    if start is not None:
        assert compaction is not None
        summary, compacted_at = compaction.summary, compaction.at
        tail = turn_map.kept_tail(compaction)
        positions = (
            turn_map.told_by(tail, compaction.turn)
            if isinstance(end, ForkAtCompaction)
            else turn_map.from_compaction(compaction, end_turn=last)
        )
        keeps_more = turn_map.keeps_more(compaction, tail)
        kept_through = turn_map.events[tail[-1]].sequence if tail else None
    kept_plan = ForkPlan(
        kind="through" if start is None else "compaction",
        sequences=turn_map.sequences(positions),
        through_message=None if at_compaction else through_message,
        to_compaction=at_compaction,
        summary=summary,
        compacted_at=compacted_at,
        keeps_more=keeps_more,
        kept_through=kept_through,
    )
    return TurnPlan(kept_plan, last=last)


def turn_running(session: SessionRecord) -> bool:
    """Whether the latest turn still runs: one parked on an approval or a question
    does, a finished one that left a question open does not."""
    return session.status in _RUNNING and not session.awaiting_answer


def noted_compaction(
    events: Sequence[EventRecord], note: str
) -> ForkCompactionOption | None:
    """The last compaction as the session's events show it: ``note`` marks one, and
    a fork that started from one says so in its origin note, without the turn to
    end at."""
    went_on = False
    for event in reversed(events):
        if event.kind == EventKind.USER_INPUT:
            went_on = False
        elif event.kind in (EventKind.AGENT_OUTPUT, EventKind.TOOL_CALL):
            went_on = True
        elif event.kind != EventKind.SYSTEM_NOTE:
            continue
        elif event.text.startswith(note):
            return ForkCompactionOption(at=event.ts, ends=not went_on)
        elif (at := event.metadata.get(FORK_COMPACTED_AT_KEY)) and isinstance(at, str):
            return ForkCompactionOption(at=datetime.fromisoformat(at), ends=False)
    return None


def refused(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


def unknown_format(record: str, why: str, program: str) -> HTTPException:
    """The refusal of a start at a message over a record not in the expected form."""
    return refused(
        f"cannot start a fork at that message: the {record} is not as Waypoint "
        f"knows it ({why}), which a newer {program} may have changed"
    )


def _exit_note(event: EventRecord) -> bool:
    return (
        event.kind == EventKind.SYSTEM_NOTE
        and event.metadata.get("status") == SessionStatus.EXITED
    )


def _ends_turn(event: EventRecord) -> bool:
    return (
        event.kind == EventKind.SYSTEM_NOTE
        and event.metadata.get("status") == SessionStatus.IDLE
    )


def map_events(
    events: Sequence[EventRecord],
    turns: Sequence[AgentTurn],
    *,
    compaction: CompactionCommand | None = None,
    matches: PromptMatcher = same_prompt,
    keys_of: EventKeys = event_keys,
    conversation_from: int | None = None,
    carried: bool = False,
) -> TurnMap:
    """Place ``events``, in sequence order, among ``turns``.

    An event is placed by an id it carries; a compaction's note and command by
    the compaction turn nearest in time; a message by its text, taking prompts in
    order; anything else with its neighbour.

    ``conversation_from`` is the sequence the session's conversation starts at,
    and ``carried`` says it was given what stands before that. What was said after
    the last event placed, or before a start it was given nothing of, the agent's
    conversation does not hold.
    """
    never_taken = _never_taken(events)
    by_key: dict[str, int] = {}
    for index, turn in enumerate(turns):
        for key in turn.keys:
            by_key.setdefault(key, index)
    placed: list[int | None] = [None] * len(events)
    for position, event in enumerate(events):
        if position in never_taken:
            continue
        for key in keys_of(event):
            if (found := by_key.get(key)) is not None:
                placed[position] = found
                break
    used: set[tuple[int, int]] = set()
    if compaction is not None:
        _place_compactions(
            events, turns, placed, used, never_taken, compaction, matches
        )
    keyed = frozenset(
        position for position, turn in enumerate(placed) if turn is not None
    )
    queued = _place_messages(events, turns, placed, used, never_taken, keyed, matches)
    started = next(
        (
            position
            for position, event in enumerate(events)
            if conversation_from is None or event.sequence >= conversation_from
        ),
        len(events),
    )
    last_placed = max(
        (position for position, turn in enumerate(placed) if turn is not None),
        default=-1,
    )
    if last_placed >= 0:
        ended = _renamed_turn_end(
            events, turns, placed, never_taken, last_placed, keys_of
        )
        last_placed = last_placed if ended is None else ended
    unwritten = next(
        (
            position
            for position in range(max(last_placed + 1, started), len(events))
            if events[position].kind in _SAID
            and position not in never_taken
            and not _card(events[position])
        ),
        None,
    )
    unheld: set[int] = set()
    if unwritten is not None:
        unheld.update(
            position
            for position in range(unwritten, len(events))
            if not _summary_outcome(events[position])
        )
    if not carried:
        # A message sent before the new conversation was followed can be in it.
        unheld.update(p for p in range(started) if placed[p] is None)
    filled = _fill(events, placed, queued, never_taken)
    if compaction is not None:
        _place_summaries(events, filled, compaction)
    kept_through, compacted_at = _kept_through(events), _compacted_at(events)
    # A session since moved to another conversation starts at no compaction.
    if conversation_from is not None and not carried:
        if kept_through is not None and kept_through < conversation_from:
            kept_through = None
        compacted_at = _compacted_at(events[started:])
    return TurnMap(
        events,
        filled,
        frozenset(never_taken),
        frozenset(queued),
        len(turns) - 1,
        keys_of,
        matches,
        frozenset(unheld),
        unwritten,
        kept_through,
        carried and conversation_from is not None,
        keyed,
        _told_in(events, turns, filled, keys_of),
        tuple(turn.at for turn in turns),
        compacted_at,
    )


def _told_in(
    events: Sequence[EventRecord],
    turns: Sequence[AgentTurn],
    filled: Sequence[int],
    keys_of: EventKeys,
) -> dict[int, int]:
    """``TurnMap.told_in`` of ``events``, placed in the turns ``filled``."""
    return {
        position: turn.told_in
        for position, (event, index) in enumerate(zip(events, filled, strict=True))
        if index != BEFORE
        and (turn := turns[index]).told_in is not None
        and (
            event.metadata.get(USER_SHELL_SENT_KEY)
            or turn.told_later.intersection(keys_of(event))
        )
    }


def _renamed_turn_end(
    events: Sequence[EventRecord],
    turns: Sequence[AgentTurn],
    placed: Sequence[int | None],
    never_taken: set[int],
    last: int,
    keys_of: EventKeys,
) -> int | None:
    """The end note of the turn of the event at ``last``, where no event names any
    of that turn's replies: what stands up to the note is the turn's, unless the
    human sent a message in between."""
    turn = placed[last]
    replies = frozenset() if turn is None else turns[turn].replies
    if not replies or any(replies.intersection(keys_of(event)) for event in events):
        return None
    for position in range(last + 1, len(events)):
        if (
            events[position].kind == EventKind.USER_INPUT
            and position not in never_taken
        ):
            break
        if _ends_turn(events[position]):
            return position
    return None


def _summary_outcome(event: EventRecord) -> bool:
    return event.metadata.get("method") in _SUMMARY_OUTCOMES


def _card(event: EventRecord) -> bool:
    """A task or question card, whose id Waypoint can have made up."""
    interaction = event.metadata.get(INTERACTION_METADATA_KEY)
    return is_todo_list_event({"metadata": event.metadata}) or (
        isinstance(interaction, dict) and interaction.get("kind") == "question"
    )


def _place_summaries(
    events: Sequence[EventRecord], turns: list[int], compaction: CompactionCommand
) -> None:
    """Give a new summary the turn of the compaction that wrote it: its note can
    follow a later message."""
    compacted: int | None = None
    for position, event in enumerate(events):
        if event.metadata.get("method") == FORK_SUMMARY_METHOD:
            if compacted is not None:
                turns[position] = compacted
        elif event.kind == EventKind.SYSTEM_NOTE and event.text.startswith(
            compaction.note
        ):
            compacted = turns[position]


def _kept_through(events: Sequence[EventRecord]) -> int | None:
    return max(
        (
            sequence
            for event in events
            if event.kind == EventKind.SYSTEM_NOTE
            and isinstance(sequence := event.metadata.get(FORK_KEPT_THROUGH_KEY), int)
        ),
        default=None,
    )


def _compacted_at(events: Sequence[EventRecord]) -> datetime | None:
    """When the compaction ran that the session's page starts at, as the origin
    note of a fork from it says."""
    return max(
        (
            datetime.fromisoformat(at)
            for event in events
            if event.kind == EventKind.SYSTEM_NOTE
            and isinstance(at := event.metadata.get(FORK_COMPACTED_AT_KEY), str)
        ),
        default=None,
    )


def _never_taken(events: Sequence[EventRecord]) -> set[int]:
    by_sequence = {event.sequence: position for position, event in enumerate(events)}
    taken_back: set[int] = set()
    last_message: int | None = None
    for position, event in enumerate(events):
        if event.kind == EventKind.USER_INPUT:
            last_message = position
        if event.kind != EventKind.SYSTEM_NOTE:
            continue
        sequence = event.metadata.get(
            NOT_DELIVERED_KEY, event.metadata.get(USER_SHELL_REFUSED_KEY)
        )
        message = by_sequence.get(sequence) if isinstance(sequence, int) else None
        if message is None and event.text.startswith(_NOT_DELIVERED_TEXT):
            message = last_message
        if message is not None:
            taken_back.update((message, position))
    return taken_back


def _place_compactions(
    events: Sequence[EventRecord],
    turns: Sequence[AgentTurn],
    placed: list[int | None],
    used: set[tuple[int, int]],
    never_taken: set[int],
    compaction: CompactionCommand,
    matches: PromptMatcher,
) -> None:
    """Place each compaction's note, and the command before it, in the
    compaction's turn."""
    open_turns = [index for index, turn in enumerate(turns) if turn.compaction]
    for position, event in enumerate(events):
        if event.kind != EventKind.SYSTEM_NOTE or not event.text.startswith(
            compaction.note
        ):
            continue
        index = placed[position]
        if index is None:
            # Not a compaction later than what follows the note.
            latest = _turn_after(placed, position, len(turns) - 1)
            index = _nearest(turns, [i for i in open_turns if i <= latest], event.ts)
        if index is None or not turns[index].compaction:
            continue
        placed[position] = index
        open_turns = [later for later in open_turns if later > index]
        command = next(
            (
                earlier
                for earlier in range(position - 1, -1, -1)
                if events[earlier].kind == EventKind.USER_INPUT
                and earlier not in never_taken
            ),
            None,
        )
        if command is None or placed[command] is not None:
            continue
        text = events[command].text
        if _claim_prompt(turns, index, used, text, matches) or text.startswith(
            compaction.command
        ):
            placed[command] = index


def _nearest(
    turns: Sequence[AgentTurn], candidates: Sequence[int], ts: datetime
) -> int | None:
    near = [
        (abs((ts - at).total_seconds()), index)
        for index in candidates
        if (at := turns[index].at) is not None
    ]
    if not near:
        return None
    apart, index = min(near)
    return index if apart <= _COMPACTION_NOTE_SECONDS else None


def _turn_after(placed: Sequence[int | None], position: int, default: int) -> int:
    """The turn of the next placed event, passing over a late one of a turn that
    had ended."""
    floor = max((turn for turn in placed[:position] if turn is not None), default=0)
    return next(
        (turn for turn in placed[position + 1 :] if turn is not None and turn >= floor),
        default,
    )


def _claim_prompt(
    turns: Sequence[AgentTurn],
    index: int,
    used: set[tuple[int, int]],
    text: str,
    matches: PromptMatcher,
) -> bool:
    for number, prompt in enumerate(turns[index].prompts):
        if (index, number) not in used and matches(text, prompt):
            used.add((index, number))
            return True
    return False


def _place_messages(
    events: Sequence[EventRecord],
    turns: Sequence[AgentTurn],
    placed: list[int | None],
    used: set[tuple[int, int]],
    never_taken: set[int],
    keyed: frozenset[int],
    matches: PromptMatcher,
) -> set[int]:
    """Give each message the turn whose prompt it is, and name those taken after
    a later turn had begun. Prompts are claimed latest first, so that a message
    sent again takes the later turn, and messages alike then take their turns in
    the order they were sent."""
    # For each event, the latest turn with an event before it, under which one is
    # late, and the first turn a message sent there can be in, which a turn's end
    # note moves on.
    begun: list[int] = []
    floors: list[int] = []
    floor = 0
    latest: int | None = None
    for event, turn in zip(events, placed, strict=True):
        begun.append(latest or 0)
        floors.append(floor)
        if turn is not None:
            floor = max(floor, turn)
            latest = turn if latest is None else max(latest, turn)
        # A message sent after a turn ended is not in it.
        if latest is not None and _ends_turn(event):
            floor = max(floor, latest + 1)
    ceiling = len(turns) - 1
    for position in range(len(events) - 1, -1, -1):
        turn = placed[position]
        if turn is not None:
            # A late event of an ended turn says nothing of those before it.
            if turn >= begun[position]:
                ceiling = min(ceiling, turn)
            continue
        event = events[position]
        if event.kind != EventKind.USER_INPUT or position in never_taken:
            continue
        for index in range(ceiling, floors[position] - 1, -1):
            if _claim_prompt(turns, index, used, event.text, matches):
                placed[position] = ceiling = index
                break
        else:
            for index in range(ceiling + 1, len(turns)):
                if _claim_prompt(turns, index, used, event.text, matches):
                    placed[position] = index
                    break
    alike: defaultdict[str, list[int]] = defaultdict(list)
    for position, event in enumerate(events):
        if position not in keyed and placed[position] is not None:
            alike[event.text.strip()].append(position)
    for positions in alike.values():
        taken = sorted(turn for p in positions if (turn := placed[p]) is not None)
        for position, turn in zip(positions, taken, strict=True):
            placed[position] = turn
    return _queued(placed, begun, keyed, len(turns) - 1)


def _queued(
    placed: Sequence[int | None],
    begun: Sequence[int],
    keyed: frozenset[int],
    last_turn: int,
) -> set[int]:
    """The positions of the messages sent during one turn and taken in a later
    one."""
    queued: set[int] = set()
    ceiling = last_turn
    for position in range(len(placed) - 1, -1, -1):
        if (turn := placed[position]) is None:
            continue
        if position in keyed:
            if turn >= begun[position]:
                ceiling = min(ceiling, turn)
        elif turn > ceiling:
            queued.add(position)
        else:
            ceiling = turn
    return queued


def _fill(
    events: Sequence[EventRecord],
    placed: Sequence[int | None],
    queued: set[int],
    never_taken: set[int],
) -> list[int]:
    """Place the rest with their neighbours. A message no prompt matched goes
    with what follows it, so a cut before that never shows it."""
    turns: list[int] = []
    previous = BEFORE
    for position, event in enumerate(events):
        turn = placed[position]
        if turn is None:
            turn = previous
            if event.kind == EventKind.USER_INPUT and position not in never_taken:
                turn = _next_placed(events, placed, position, previous)
        if position not in queued and position not in never_taken:
            previous = max(previous, turn)
        turns.append(turn)
    return turns


def _next_placed(
    events: Sequence[EventRecord],
    placed: Sequence[int | None],
    position: int,
    previous: int,
) -> int:
    for later in range(position + 1, len(events)):
        if (turn := placed[later]) is None or turn < previous:
            continue
        if events[later].kind == EventKind.USER_INPUT:
            break
        return turn
    return previous
