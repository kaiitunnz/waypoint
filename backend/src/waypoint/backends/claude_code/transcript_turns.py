"""The turns and compactions of a Claude transcript, with where each ends in the
file.

Both Claude interfaces write the same transcript, and a copy of its first bytes
resumes as the conversation stood there, so a turn or a compaction is a cut at
the byte after it. A turn opens at a prompt, a task notification, another
session's message, a ``!`` command or a ``/compact``; tool results, injected
records and command output continue it.
"""

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from waypoint.attachments import without_listing
from waypoint.backends.claude_code.normalize import (
    classify_injected_user_turn,
    shell_input_command,
)
from waypoint.backends.claude_code.threads import parse_iso_timestamp
from waypoint.backends.claude_code.turn_boundaries import is_interrupt_marker

# The module, not its names: it imports this package, so either can be imported first.
from waypoint.backends.claude_tty import normalize as tty_normalize
from waypoint.fork_points import AgentTurn

_CHAIN_TYPES = frozenset({"user", "assistant", "system", "attachment"})
_OUTPUT_PREFIXES = (
    "<local-command-stdout>",
    "<local-command-stderr>",
    "<local-command-caveat>",
    "<bash-stdout>",
    "<bash-stderr>",
)
_COMPACT_COMMAND = "/compact"
# What Claude writes around a compaction's summary, addressed to the model.
_SUMMARY_HEADING = "Summary:\n"
_SUMMARY_TRAILERS = (
    "\n\nIf you need specific details from before compaction",
    "\n\nThe messages after this summary",
    "\n\nRecent messages are preserved",
    "\n\nContinue the conversation from where",
    "\nPlease continue the conversation from where",
)


@dataclass(frozen=True)
class ClaudeCompaction:
    # The turn it ran in.
    turn: int
    # The byte after what it wrote: its summary and what it re-added.
    end: int
    at: datetime | None
    summary: str | None
    # The ids of the events it kept word for word, and the prompts among them.
    kept: frozenset[str]
    kept_prompts: tuple[str, ...]
    # The ids of what its turn holds after it.
    after: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ClaudeTranscript:
    turns: tuple[AgentTurn, ...]
    # The byte after each turn's last record.
    ends: tuple[int, ...]
    compactions: tuple[ClaudeCompaction, ...]


@dataclass
class _Turn:
    keys: set[str] = field(default_factory=set)
    prompts: list[str] = field(default_factory=list)
    compaction: bool = False
    at: datetime | None = None
    end: int = 0


@dataclass
class _Compaction:
    turn: int
    end: int
    at: datetime | None
    preserved: list[str]
    summary: str | None = None
    open: bool = True
    after: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class _Record:
    ids: tuple[str, ...]
    prompt: str | None


def prompt_matches(message: str, prompt: str) -> bool:
    """Whether the human's ``message`` is what Claude recorded as ``prompt``: one
    typed into a pane loses whitespace, and attachments add a listing."""
    typed = tty_normalize.TypedPrompt(
        without_listing(prompt), datetime.min, False, False
    )
    return typed.matches(message)


def scan_transcript(lines: Iterable[bytes]) -> ClaudeTranscript:
    """Read ``lines``, each with its newline. A line without one is still being
    written, and ends the read."""
    turns: list[_Turn] = []
    compactions: list[_Compaction] = []
    records: dict[str, _Record] = {}
    offset = 0
    for line in lines:
        if not line.endswith(b"\n"):
            break
        offset += len(line)
        record = _parse(line)
        if record is None:
            continue
        uuid = record.get("uuid")
        if not isinstance(uuid, str) or record.get("type") not in _CHAIN_TYPES:
            continue
        compaction = compactions[-1] if compactions else None
        if record.get("isSidechain"):
            if turns:
                turns[-1].end = offset
            continue
        if _is_boundary(record):
            metadata = record.get("compactMetadata") or {}
            at = _timestamp(record)
            if metadata.get("trigger") == "manual" or not turns:
                turns.append(_Turn(compaction=True, at=at))
            turns[-1].end = offset
            turns[-1].keys.add(uuid)
            preserved = (metadata.get("preservedMessages") or {}).get("uuids")
            compactions.append(
                _Compaction(
                    len(turns) - 1,
                    offset,
                    at,
                    (
                        [p for p in preserved if isinstance(p, str)]
                        if isinstance(preserved, list)
                        else []
                    ),
                )
            )
            continue
        ids, prompt, opens = _read(record, uuid)
        records[uuid] = _Record(ids, prompt)
        if compaction is not None and compaction.open:
            if record.get("isCompactSummary"):
                compaction.summary = _shown_summary(_text_of(record))
            if _ends_compaction(record, prompt, opens):
                compaction.open = False
            else:
                compaction.end = offset
                # The command that asked for it, which Claude writes after it.
                if prompt is not None and prompt.startswith(_COMPACT_COMMAND):
                    opens = False
        if opens:
            turns.append(_Turn(at=_timestamp(record)))
        if not turns:
            continue
        turn = turns[-1]
        turn.end = offset
        turn.keys.update(ids)
        if prompt is not None:
            turn.prompts.append(prompt)
        if (
            compaction is not None
            and not compaction.open
            and compaction.turn == len(turns) - 1
        ):
            compaction.after.update(ids)
    return ClaudeTranscript(
        tuple(
            AgentTurn(
                frozenset(turn.keys), tuple(turn.prompts), turn.compaction, turn.at
            )
            for turn in turns
        ),
        tuple(turn.end for turn in turns),
        tuple(_finished(compaction, records) for compaction in compactions),
    )


def _shown_summary(text: str) -> str:
    """The summary itself, without what Claude wraps it in."""
    _, heading, body = text.partition(_SUMMARY_HEADING)
    text = body if heading else text
    for trailer in _SUMMARY_TRAILERS:
        text = text.partition(trailer)[0]
    return text.strip()


def _finished(compaction: _Compaction, records: dict[str, _Record]) -> ClaudeCompaction:
    kept: set[str] = set()
    prompts: list[str] = []
    for uuid in compaction.preserved:
        if (record := records.get(uuid)) is not None:
            kept.update(record.ids)
            if record.prompt is not None:
                prompts.append(record.prompt)
    return ClaudeCompaction(
        compaction.turn,
        compaction.end,
        compaction.at,
        compaction.summary,
        frozenset(kept),
        tuple(prompts),
        frozenset(compaction.after),
    )


def _ends_compaction(record: dict[str, Any], prompt: str | None, opens: bool) -> bool:
    """Whether ``record`` is past what a compaction wrote after its boundary."""
    if record.get("type") == "assistant":
        return True
    if _content_blocks(record, "tool_result"):
        return True
    return opens and not (prompt or "").startswith(_COMPACT_COMMAND)


def _read(
    record: dict[str, Any], uuid: str
) -> tuple[tuple[str, ...], str | None, bool]:
    """The ids of a chain record's events, its prompt if it holds one, and
    whether it opens a turn."""
    ids = [uuid]
    message = record.get("message")
    message = message if isinstance(message, dict) else {}
    if isinstance(message_id := message.get("id"), str):
        ids.append(message_id)
    for block in _content_blocks(record, "tool_use"):
        if isinstance(block_id := block.get("id"), str):
            ids.append(block_id)
    for block in _content_blocks(record, "tool_result"):
        if isinstance(block_id := block.get("tool_use_id"), str):
            ids.append(block_id)
    typed = tty_normalize.typed_prompt(record)
    prompt = typed.text if typed is not None else None
    if record.get("type") != "user":
        return tuple(ids), prompt, False
    content = message.get("content")
    if record.get("isMeta") or record.get("isCompactSummary"):
        return tuple(ids), None, False
    if _content_blocks(record, "tool_result") or is_interrupt_marker(content):
        return tuple(ids), None, False
    if isinstance(content, str):
        if content.lstrip().startswith(_OUTPUT_PREFIXES):
            return tuple(ids), None, False
        if (command := shell_input_command(content)) is not None:
            return tuple(ids), f"!{command}", True
        injected = classify_injected_user_turn(record, content)
        if injected == "continuation":
            return tuple(ids), None, False
        if injected in {"task_notification", "peer_message"}:
            return tuple(ids), None, True
        return tuple(ids), prompt if prompt is not None else content, True
    return tuple(ids), prompt if prompt is not None else _text_of(record), True


def _parse(line: bytes) -> dict[str, Any] | None:
    try:
        record = json.loads(line)
    except ValueError:
        return None
    return record if isinstance(record, dict) else None


def _is_boundary(record: dict[str, Any]) -> bool:
    return (
        record.get("type") == "system" and record.get("subtype") == "compact_boundary"
    )


def _timestamp(record: dict[str, Any]) -> datetime | None:
    stamp = record.get("timestamp")
    return parse_iso_timestamp(stamp) if isinstance(stamp, str) else None


def _content_blocks(record: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return []
    return [
        block
        for block in content
        if isinstance(block, dict) and block.get("type") == kind
    ]


def _text_of(record: dict[str, Any]) -> str:
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content
    return "\n".join(
        str(block.get("text") or "") for block in _content_blocks(record, "text")
    )
