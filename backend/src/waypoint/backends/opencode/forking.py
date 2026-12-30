"""Forking part of an OpenCode session.

A fork takes the message it stops before, and the server gives the copied
messages new ids, which the events copied to the fork take.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from waypoint.backends.opencode.normalize import item_timestamp
from waypoint.fork_points import AgentTurn, event_keys
from waypoint.schemas import EventRecord


@dataclass(frozen=True)
class OpenCodeCut:
    """The first message the fork leaves out; ``None`` keeps them all."""

    before: str | None


@dataclass(frozen=True)
class OpenCodeCompaction:
    turn: int
    at: datetime | None
    summary: str | None
    # The ids of the events it kept word for word, and the prompts among them.
    kept: frozenset[str]
    kept_prompts: tuple[str, ...]
    # The ids of what its turn holds after it.
    after: frozenset[str] = frozenset()


@dataclass(frozen=True)
class OpenCodeTurns:
    turns: tuple[AgentTurn, ...]
    # The id of each turn's first message.
    openers: tuple[str, ...]
    compaction: OpenCodeCompaction | None

    def cut_after(self, turn: int) -> OpenCodeCut:
        later = turn + 1
        return OpenCodeCut(self.openers[later] if later < len(self.openers) else None)


def read_turns(messages: Sequence[Any]) -> OpenCodeTurns:
    """A turn opens at a prompt, a shell command or a compaction."""
    keys: list[set[str]] = []
    prompts: list[list[str]] = []
    openers: list[str] = []
    marks: list[tuple[bool, datetime | None]] = []
    seen: list[tuple[str, set[str], str | None]] = []
    compaction: tuple[int, dict[str, Any]] | None = None
    for message in messages:
        if not isinstance(message, dict) or not isinstance(
            message_id := message.get("id"), str
        ):
            continue
        kind = message.get("type")
        ids = {message_id} | _part_ids(message)
        prompt = None
        if kind == "user":
            prompt = str(message.get("text") or "") or None
        elif kind == "shell":
            prompt = f"!{message.get('command') or ''}"
            ids.add(str(message.get("shellID") or message_id))
        if kind in {"user", "shell", "compaction"} or not openers:
            openers.append(message_id)
            keys.append(set())
            prompts.append([])
            marks.append((kind == "compaction", item_timestamp(message, "created")))
        keys[-1].update(ids)
        if prompt is not None:
            prompts[-1].append(prompt)
        if kind == "compaction":
            compaction = (len(openers) - 1, message)
        seen.append((message_id, ids, prompt))
    turns = tuple(
        AgentTurn(frozenset(found), tuple(said), is_compaction, at)
        for found, said, (is_compaction, at) in zip(keys, prompts, marks, strict=True)
    )
    return OpenCodeTurns(
        turns, tuple(openers), _compaction(compaction, turns, openers, seen)
    )


def _compaction(
    found: tuple[int, dict[str, Any]] | None,
    turns: Sequence[AgentTurn],
    openers: Sequence[str],
    seen: Sequence[tuple[str, set[str], str | None]],
) -> OpenCodeCompaction | None:
    if found is None:
        return None
    turn, message = found
    metadata = message.get("metadata")
    keep_id = metadata.get("keepID") if isinstance(metadata, dict) else None
    ids = [message_id for message_id, _, _ in seen]
    kept: set[str] = set()
    kept_prompts: list[str] = []
    if keep_id in ids:
        for message_id, found_ids, prompt in seen[ids.index(keep_id) :]:
            if message_id == message.get("id"):
                break
            kept.update(found_ids)
            if prompt is not None:
                kept_prompts.append(prompt)
    after: set[str] = set()
    for later_id, later_ids, _ in seen[ids.index(message["id"]) + 1 :]:
        if later_id in openers:
            break
        after.update(later_ids)
    summary = message.get("summary")
    return OpenCodeCompaction(
        turn,
        turns[turn].at,
        summary if isinstance(summary, str) and summary else None,
        frozenset(kept),
        tuple(kept_prompts),
        frozenset(after),
    )


def _part_ids(message: dict[str, Any]) -> set[str]:
    return {
        part["id"]
        for part in message.get("content") or ()
        if isinstance(part, dict) and isinstance(part.get("id"), str)
    }


def opencode_keys(event: EventRecord) -> Iterable[str]:
    """An event's ids, and the message a text part's id names."""
    for key in event_keys(event):
        yield key
        message_id, found, _ = key.partition(":")
        if found:
            yield message_id


def renamed_messages(source: Sequence[Any], fork: Sequence[Any]) -> dict[str, str]:
    """The fork's id of each source message it copied, by position."""
    return {
        old["id"]: new["id"]
        for old, new in zip(source, fork, strict=False)
        if isinstance(old, dict)
        and isinstance(new, dict)
        and isinstance(old.get("id"), str)
        and isinstance(new.get("id"), str)
        and old.get("type") == new.get("type")
    }
