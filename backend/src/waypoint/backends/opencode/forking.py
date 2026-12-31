"""Forking part of an OpenCode session.

A fork takes the message it stops before, and the server gives the copied
messages new ids, which the events copied to the fork take. A fork that starts
at a later turn is imported from the source's export, under ids chosen here.
"""

import secrets
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, NamedTuple

from waypoint.backends.opencode.normalize import item_timestamp
from waypoint.fork_points import AgentTurn, CompactionPoint, event_keys
from waypoint.schemas import EventRecord


@dataclass(frozen=True)
class OpenCodeCut:
    """The first message the fork leaves out; ``None`` keeps them all."""

    before: str | None


# How much of an id a copy keeps: its prefix and time, which its order follows.
_ID_STEM = 16
# The kinds of message that hold what was said and done.
_MESSAGES = frozenset({"user", "shell", "assistant"})


class ExportFormatError(ValueError):
    """An export is not in the form a copy of some of its turns reads."""


@dataclass(frozen=True)
class OpenCodeStart:
    """A session to import: the source's export from a later turn."""

    payload: dict[str, Any]
    # The new id of each message it holds, by its id in the source.
    renamed: dict[str, str]


@dataclass(frozen=True)
class OpenCodeTurns:
    turns: tuple[AgentTurn, ...]
    # The id of each turn's first message.
    openers: tuple[str, ...]
    compaction: CompactionPoint | None
    # The first turn holding a message, a command or a compaction.
    first_said: int

    def cut_after(self, turn: int) -> OpenCodeCut:
        return OpenCodeCut(self.opener_after(turn))

    def opener_after(self, turn: int) -> str | None:
        later = turn + 1
        return self.openers[later] if later < len(self.openers) else None

    def compacted(self) -> list[int]:
        return [index for index, turn in enumerate(self.turns) if turn.compaction]

    def begins_at(self, turn: int) -> bool:
        """Whether nothing was said before ``turn``."""
        return turn <= self.first_said


class _Seen(NamedTuple):
    """A message of the session, as it was read."""

    message_id: str
    ids: set[str]
    prompt: str | None
    kind: Any
    # The command whose result it passes on.
    command: str | None


def read_turns(messages: Sequence[Any]) -> OpenCodeTurns:
    """A turn opens at a prompt, a shell command or a compaction."""
    keys: list[set[str]] = []
    prompts: list[list[str]] = []
    openers: list[str] = []
    marks: list[tuple[bool, datetime | None]] = []
    seen: list[_Seen] = []
    replies: list[set[str]] = []
    # The turn of each command, and of the note that tells the model its result.
    commands: dict[int, str] = {}
    told: dict[str, int] = {}
    compaction: tuple[int, dict[str, Any]] | None = None
    first_said: int | None = None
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
            ids.add(_shell_id(message))
        if kind in {"user", "shell", "compaction"} or not openers:
            openers.append(message_id)
            keys.append(set())
            prompts.append([])
            replies.append(set())
            marks.append((kind == "compaction", item_timestamp(message, "created")))
        # Without the flag, OpenCode sends the command and its output in place.
        if kind == "shell" and (message.get("metadata") or {}).get("background"):
            commands[len(openers) - 1] = _shell_id(message)
        elif (command := _command_told_of(message)) is not None:
            told[command] = len(openers) - 1
        keys[-1].update(ids)
        if prompt is not None:
            prompts[-1].append(prompt)
        if kind == "compaction":
            compaction = (len(openers) - 1, message)
        if first_said is None and kind in _MESSAGES | {"compaction"}:
            first_said = len(openers) - 1
        seen.append(_Seen(message_id, ids, prompt, kind, _command_told_of(message)))
        if kind == "assistant":
            replies[-1].add(message_id)
    turns = tuple(
        AgentTurn(
            frozenset(found),
            tuple(said),
            is_compaction,
            at,
            replies=frozenset(answered),
            told_later=frozenset({commands[index]} if index in commands else ()),
            told_in=(
                told.get(commands[index], len(openers)) if index in commands else None
            ),
        )
        for index, (found, said, (is_compaction, at), answered) in enumerate(
            zip(keys, prompts, marks, replies, strict=True)
        )
    )
    return OpenCodeTurns(
        turns,
        tuple(openers),
        _compaction(compaction, turns, openers, seen, set().union(*replies)),
        len(turns) if first_said is None else first_said,
    )


def _compaction(
    found: tuple[int, dict[str, Any]] | None,
    turns: Sequence[AgentTurn],
    openers: Sequence[str],
    seen: Sequence["_Seen"],
    replies: set[str],
) -> CompactionPoint | None:
    if found is None:
        return None
    turn, message = found
    metadata = message.get("metadata")
    keep_id = metadata.get("keepID") if isinstance(metadata, dict) else None
    ids = [read.message_id for read in seen]
    kept: set[str] = set()
    kept_prompts: list[str] = []
    if keep_id in ids:
        for read in seen[ids.index(keep_id) :]:
            if read.message_id == message.get("id"):
                break
            if read.command is not None:
                # A kept note carries its command's result past the compaction.
                kept.add(read.command)
                kept_prompts.extend(
                    other.prompt
                    for other in seen
                    if other.prompt and read.command in other.ids
                )
            if read.kind not in _MESSAGES:
                continue
            kept.update(read.ids)
            if read.prompt is not None:
                kept_prompts.append(read.prompt)
    after: set[str] = set()
    for later in seen[ids.index(message["id"]) + 1 :]:
        if later.message_id in openers:
            break
        # Only a reply shows that the turn went on; a switch or a system message
        # does not.
        if later.message_id in replies:
            after.update(later.ids)
    summary = message.get("summary")
    return CompactionPoint(
        turn,
        frozenset(kept),
        tuple(kept_prompts),
        frozenset(after),
        at=turns[turn].at,
        summary=summary if isinstance(summary, str) and summary else None,
    )


def _shell_id(message: Mapping[str, Any]) -> str:
    return str(message.get("shellID") or message.get("id"))


def _command_told_of(message: Mapping[str, Any]) -> str | None:
    """The command whose result ``message`` passes on to the model."""
    metadata = message.get("metadata") or {}
    if message.get("type") != "synthetic" or metadata.get("source") != "shell":
        return None
    return metadata.get("shellID")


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


def renamed_item_id(renamed: Mapping[str, str], item_id: str) -> str | None:
    """The fork's id of an item of a copied message, whose id is the message's or
    ``message:part``."""
    message_id, separator, part = item_id.partition(":")
    new = renamed.get(message_id)
    return None if new is None else f"{new}{separator}{part}"


def started_export(
    export: Any, first_opener: str, end_opener: str | None
) -> OpenCodeStart:
    """The session ``export`` describes, holding what runs from the message
    ``first_opener`` up to ``end_opener``, without the model's reasoning, as a
    new session: its own id, new message ids, no usage yet."""
    info, messages = _exported(export)
    ids = [message["id"] for message in messages]
    if first_opener not in ids or (end_opener is not None and end_opener not in ids):
        raise ExportFormatError("a turn of the conversation is not in it")
    first = ids.index(first_opener)
    end = len(ids) if end_opener is None else ids.index(end_opener)
    token = secrets.token_hex(4)
    renamed: dict[str, str] = {}
    copied: list[dict[str, Any]] = []
    held = _told_for(messages, first) + messages[first:end]
    commands = {_shell_id(message) for message in held if message["type"] == "shell"}
    for index, message in enumerate(held):
        # A command's result goes only with its command.
        if (command := _command_told_of(message)) and command not in commands:
            continue
        if (kept := _without_reasoning(message)) is None:
            continue
        renamed[message["id"]] = f"{message['id'][:_ID_STEM]}{token}{index:06d}"
        copied.append({**kept, "id": renamed[message["id"]]})
    if not any(message["type"] in {"user", "shell"} for message in copied):
        raise ExportFormatError("its turns hold no message")
    new = {k: v for k, v in info.items() if k not in ("parentID", "outcome")}
    new["id"] = f"{info['id'][:_ID_STEM]}{secrets.token_hex(7)}"
    new["cost"] = 0
    new["tokens"] = {
        "input": 0,
        "output": 0,
        "reasoning": 0,
        "cache": {"read": 0, "write": 0},
    }
    return OpenCodeStart(
        {"info": new, "messages": copied, "location": info["location"]}, renamed
    )


def _told_for(messages: list[dict[str, Any]], first: int) -> list[dict[str, Any]]:
    """What OpenCode told the model for the message at ``first``, which goes with
    it: the notes it wrote just before. A result it passed on there, of a command
    or a background task, is of an earlier turn and names its source."""
    start = first
    while start and messages[start - 1]["type"] == "synthetic":
        start -= 1
    return [
        message
        for message in messages[start:first]
        if not (message.get("metadata") or {}).get("source")
    ]


def _exported(export: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    info = export.get("info") if isinstance(export, dict) else None
    messages = export.get("messages") if isinstance(export, dict) else None
    if not (
        isinstance(info, dict)
        and isinstance(info.get("id"), str)
        and isinstance(info.get("location"), dict)
    ):
        raise ExportFormatError("it does not describe a session")
    if not isinstance(messages, list) or not all(
        isinstance(message, dict)
        and isinstance(message.get("id"), str)
        and isinstance(message.get("type"), str)
        for message in messages
    ):
        raise ExportFormatError("it does not list the session's messages")
    return info, messages


def _without_reasoning(message: dict[str, Any]) -> dict[str, Any] | None:
    """``message`` without the model's reasoning, ``None`` when that leaves a
    reply empty."""
    content = message.get("content")
    if message["type"] != "assistant":
        return message
    if not isinstance(content, list):
        raise ExportFormatError("a reply is not a list of parts")
    said = [
        part
        for part in content
        if not (isinstance(part, dict) and part.get("type") == "reasoning")
    ]
    if content and not said:
        return None
    return {**message, "content": said}
