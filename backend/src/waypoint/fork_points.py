"""Which of a session's events belong to which turn of its agent's conversation.

A fork cuts between turns, and the events its page shows stop where the agent's
conversation does. Each agent reads its own record into ``AgentTurn``s; this
module places the session's events among them and names the events a cut keeps.
"""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from fastapi import HTTPException, status

from waypoint.attachments import without_listing
from waypoint.backends.base import ForkPlan
from waypoint.events import (
    FORK_COMPACTED_AT_KEY,
    NOT_DELIVERED_KEY,
    USER_SHELL_REFUSED_KEY,
)
from waypoint.schemas import (
    EventKind,
    EventRecord,
    ForkAtCompaction,
    ForkBefore,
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


# Whether a message the human sent is the one an agent's record holds as a prompt.
PromptMatcher = Callable[[str, str], bool]
EventKeys = Callable[[EventRecord], Iterable[str]]


def same_prompt(text: str, prompt: str) -> bool:
    return text.strip() == without_listing(prompt).strip()


def event_keys(event: EventRecord) -> Iterable[str]:
    for name in ("item_id", "tool_use_id", "turn_id"):
        if isinstance(value := event.metadata.get(name), str) and value:
            yield value


def excerpt(text: str, limit: int = 60) -> str:
    """The first words of a message, on one line."""
    line = " ".join(text.split())
    return line if len(line) <= limit else f"{line[: limit - 1].rstrip()}…"


@dataclass(frozen=True)
class CompactionCommand:
    command: str
    note: str


@dataclass(frozen=True)
class CompactionPoint:
    """An agent's compaction, among its turns."""

    # The turn it ran in.
    turn: int
    # The ids of the events it kept word for word, and the prompts among them.
    kept: frozenset[str] = frozenset()
    kept_prompts: tuple[str, ...] = ()
    # The ids of what its turn holds after it.
    after: frozenset[str] = frozenset()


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

    def index_of(self, sequence: int) -> int | None:
        for index, event in enumerate(self.events):
            if event.sequence == sequence:
                return index
        return None

    def turns_through(self, end: ForkThrough | ForkBefore, *, running: bool) -> int:
        """The last turn a fork ending at ``end`` keeps, ``-1`` when it keeps
        none. Raises a 409 naming the event when it cannot end there."""
        turn = self._taken_turn(end.sequence)
        if isinstance(end, ForkBefore):
            return turn - 1
        if running and turn == self.last_turn:
            raise refused(
                f"the turn holding {self._named(end.sequence)} is still running; "
                "fork through an earlier one, or once it ends"
            )
        return turn

    def turn_from(
        self, sequence: int, *, end_turn: int, compacted: Iterable[int]
    ) -> int:
        """The turn a fork starting at ``sequence`` starts with, for one that ends
        with ``end_turn`` over a conversation compacted in the turns
        ``compacted``. Raises a 409 naming the event when it cannot start there."""
        turn = self._taken_turn(sequence)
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

    def before_first_turn(self) -> list[int]:
        """The positions of the events that came before the first turn."""
        return self._without_exit(self._up_to(BEFORE))

    def until_compaction(
        self, compaction: CompactionPoint, keys_of: EventKeys
    ) -> list[int]:
        """The positions of the events before ``compaction``."""
        later = self._after(compaction, keys_of)
        return [
            position
            for position in self._up_to(compaction.turn)
            if position not in later
        ]

    def from_compaction(
        self,
        compaction: CompactionPoint,
        keys_of: EventKeys,
        *,
        end_turn: int | None = None,
        matches: PromptMatcher = same_prompt,
    ) -> list[int]:
        """The positions of what ``compaction`` kept word for word and of what
        followed it, up to and including ``end_turn``. Raises a 409 when the
        fork ends before the compaction."""
        if end_turn is not None and end_turn < compaction.turn:
            raise refused("the last compaction came after the point the fork ends at")
        later = self._after(compaction, keys_of)
        if end_turn is not None:
            later &= set(self._up_to(end_turn))
        kept = self.kept_tail(compaction.kept, compaction.kept_prompts, matches)
        return self._without_exit(sorted(later.union(kept)))

    def _without_exit(self, positions: list[int]) -> list[int]:
        """Drop the notes of the source's exit from the end: the fork's page is of
        a session that runs."""
        while positions and _exit_note(self.events[positions[-1]]):
            positions.pop()
        return positions

    def _after(self, compaction: CompactionPoint, keys_of: EventKeys) -> set[int]:
        first = next(
            (
                position
                for position, turn in enumerate(self.turns)
                if turn == compaction.turn
                and compaction.after.intersection(keys_of(self.events[position]))
            ),
            None,
        )
        return {
            position
            for position, turn in enumerate(self.turns)
            if position not in self.never_taken
            and (
                turn > compaction.turn
                or (turn == compaction.turn and first is not None and position >= first)
            )
        }

    def _named(self, sequence: int) -> str:
        index = self.index_of(sequence)
        text = "" if index is None else self.events[index].text
        return f"“{excerpt(text)}”" if text.strip() else f"{sequence}"

    def _taken_turn(self, sequence: int) -> int:
        """The turn that holds the event ``sequence``."""
        index = self.index_of(sequence)
        if index is None:
            raise refused(f"the session has no event {sequence}")
        if index in self.never_taken:
            raise refused(f"the agent never took the message {self._named(sequence)}")
        turn = self.turns[index]
        if turn == BEFORE:
            raise refused(
                f"the agent's conversation does not hold {self._named(sequence)}"
            )
        return turn

    def _up_to(self, turn: int) -> list[int]:
        """The positions of the events up to and including ``turn``."""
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
            if position not in self.never_taken and self.turns[position] <= turn
        ]
        if cut < len(self.events):
            kept = self._until_turn_end(kept, turn)
        return kept

    def _until_turn_end(self, kept: list[int], turn: int) -> list[int]:
        """Drop what followed the turn's end note: it belongs to the next turn."""
        start = next((p for p in kept if self.turns[p] == turn), None)
        if start is None:
            return kept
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

    def kept_tail(
        self,
        keys: frozenset[str],
        prompts: Sequence[str],
        matches: PromptMatcher = same_prompt,
    ) -> list[int]:
        """The positions of what a compaction kept word for word: the span of
        events its ids name, from the message that opened it."""
        named = [
            position
            for position, event in enumerate(self.events)
            if keys.intersection(event_keys(event))
        ]
        if not named:
            return []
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
            matches(self.events[opener].text, prompt) for prompt in prompts
        ):
            first = opener
        return [
            position
            for position in range(first, last + 1)
            if position not in self.never_taken
        ]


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
    keys_of: EventKeys = event_keys,
    matches: PromptMatcher = same_prompt,
    carries_over: bool = False,
    cuts_inside_turns: bool = False,
) -> TurnPlan:
    """The turns and events a fork from ``start`` to ``end`` keeps.

    ``compaction`` is the conversation's last one, ``compacted`` the turns any ran
    in, and ``running`` whether its latest turn still runs. ``carries_over`` says
    the conversation holds something before its first turn, which the session's
    page shows, and ``cuts_inside_turns`` that the agent can end a fork part way
    through one. Raises a 409 naming the point that cannot be honoured.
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
    if isinstance(end, ForkThrough | ForkBefore):
        last = turn_map.turns_through(end, running=running)
        if last >= 0:
            positions = turn_map.through(last)
            through_message = turn_map.opening_message(last, positions)
        elif start is None:
            if not carries_over:
                return TurnPlan(ForkPlan(kind="nothing"), last=BEFORE)
            positions = turn_map.before_first_turn()
    elif isinstance(end, ForkAtCompaction):
        assert compaction is not None
        if compaction.after and not cuts_inside_turns:
            raise refused(
                "the last compaction did not end its turn, so a fork cannot end with it"
            )
        last = compaction.turn
        positions = turn_map.until_compaction(compaction, keys_of)
    if isinstance(start, ForkFromMessage):
        until = turn_map.last_turn if last is None else last
        first = turn_map.turn_from(start.sequence, end_turn=until, compacted=compacted)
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
    if start is not None:
        assert compaction is not None
        positions = (
            turn_map.kept_tail(compaction.kept, compaction.kept_prompts, matches)
            if isinstance(end, ForkAtCompaction)
            else turn_map.from_compaction(
                compaction, keys_of, end_turn=last, matches=matches
            )
        )
    kept_plan = ForkPlan(
        kind="through" if start is None else "compaction",
        sequences=turn_map.sequences(positions),
        through_message=None if at_compaction else through_message,
        to_compaction=at_compaction,
    )
    return TurnPlan(kept_plan, last=last)


def turn_running(session: SessionRecord) -> bool:
    """Whether the session's latest turn still runs, waiting on the human
    included."""
    return session.status in _RUNNING and not session.awaiting_answer


def noted_compaction(
    events: Sequence[EventRecord], note: str
) -> tuple[datetime, bool] | None:
    """When the last compaction ran and whether a fork can end with it, as the
    session's events show it: ``note`` marks one, and a fork that started from one
    says so in its origin note, without the turn to end at."""
    went_on = False
    for event in reversed(events):
        if event.kind == EventKind.USER_INPUT:
            went_on = False
        elif event.kind in (EventKind.AGENT_OUTPUT, EventKind.TOOL_CALL):
            went_on = True
        elif event.kind != EventKind.SYSTEM_NOTE:
            continue
        elif event.text.startswith(note):
            return event.ts, not went_on
        elif (at := event.metadata.get(FORK_COMPACTED_AT_KEY)) and isinstance(at, str):
            return datetime.fromisoformat(at), False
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
) -> TurnMap:
    """Place ``events``, in sequence order, among ``turns``.

    An event is placed by an id it carries; a compaction's note and command by
    the compaction turn nearest in time; a message by its text, taking prompts in
    order; anything else with its neighbour.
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
    queued = _place_messages(events, turns, placed, used, never_taken, matches)
    return TurnMap(
        events,
        _fill(events, placed, queued, never_taken),
        frozenset(never_taken),
        frozenset(queued),
        len(turns) - 1,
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
    matches: PromptMatcher,
) -> set[int]:
    """Give each message the turn whose prompt it is, latest first, so that a
    message sent again takes the later turn."""
    floors: list[int] = []
    floor = 0
    for turn in placed:
        floors.append(floor)
        if turn is not None:
            floor = max(floor, turn)
    queued: set[int] = set()
    ceiling = len(turns) - 1
    for position in range(len(events) - 1, -1, -1):
        turn = placed[position]
        if turn is not None:
            # A late event of an ended turn says nothing of those before it.
            if turn >= floors[position]:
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
                    queued.add(position)
                    break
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
