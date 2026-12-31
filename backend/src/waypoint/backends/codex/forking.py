"""Forking part of a Codex thread.

``thread/fork`` takes the last turn the fork keeps from Codex 0.143.0 on, and an
older app server ignores it and forks the whole thread, so the binary that will
run the fork is asked its version first and the fork is read back after. A fork
that starts at a later turn is a new thread given the source rollout's items.
"""

import asyncio
import json
import logging
import re
import subprocess
import time
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

from openai_codex.client import CodexConfig, _resolve_codex_bin
from openai_codex.generated.v2_all import Turn, TurnStatus

from waypoint.backends.base import CompactionSummary
from waypoint.backends.codex.history import user_message_text
from waypoint.backends.transcript_fs_remote import (
    RemoteTranscriptFilesystem,
    transcript_lines,
)
from waypoint.backends.transcript_fs_remote_script import last_compacted
from waypoint.backends.transcripts import TranscriptUnavailableError
from waypoint.fork_points import AgentTurn, CompactionPoint, event_keys
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.schemas import EventRecord

log = logging.getLogger(__name__)

MIN_PARTIAL_FORK_VERSION = (0, 143, 0)
# As ``--version`` prints it; a shell's startup files can print numbers of their own.
_VERSION_RE = re.compile(r"codex(?:-cli)? (\d+)\.(\d+)\.(\d+)")
_VERSION_TIMEOUT_SECONDS = 15.0
# How long a launch target's version is cached.
_REMOTE_VERSION_SECONDS = 300.0
# The content of a user message that Codex writes about the session.
_CONTEXT_KINDS = ("agents_md.", "environments.")
# What Codex writes before a compaction's summary, addressed to the next model.
_HANDOFF_END = "to assist with your own analysis:"
_COMPACTION_ITEM = "contextCompaction"
# The kinds of rollout item a copy of some of a thread's turns carries over.
_CARRIED_ITEMS = frozenset(
    {
        "agent_message",
        "custom_tool_call",
        "custom_tool_call_output",
        "function_call",
        "function_call_output",
        "image_generation_call",
        "local_shell_call",
        "message",
        "tool_search_call",
        "tool_search_output",
        "web_search_call",
    }
)
# The kinds it leaves: reasoning, which the model wrote against what came before
# it, and what Codex keeps for itself.
_LEFT_ITEMS = frozenset(
    {
        "additional_tools",
        "compaction_trigger",
        "configuration_update",
        "ghost_snapshot",
        "reasoning",
    }
)


@dataclass(frozen=True)
class CodexCut:
    """The last turn the fork keeps."""

    turn_id: str


@dataclass(frozen=True)
class CodexStart:
    """The items a new thread is given, for a fork that starts at a later turn."""

    items: tuple[dict[str, Any], ...]


class RolloutFormatError(ValueError):
    """A rollout is not in the form a copy of some of its turns reads."""


class RolloutPart(NamedTuple):
    """A file that holds some of a thread's history."""

    path: str
    # How many of its bytes are the thread's, ``None`` for all of them.
    end: int | None = None


class _ReadVersion(NamedTuple):
    # When it was read, on the monotonic clock.
    at: float
    version: tuple[int, ...]


class CodexVersions:
    """The versions Codex binaries report, kept once read: per build for a local
    one, for a few minutes for a remote one."""

    def __init__(self) -> None:
        self._local: dict[tuple[str, int], tuple[int, ...]] = {}
        self._remote: dict[tuple[str, str], _ReadVersion] = {}

    async def takes_a_cut(
        self,
        local_bin: str | None,
        launch_target: SshLaunchTargetConfig | None,
        remote_bin: str | None,
    ) -> bool:
        """Whether the binary that would run the fork forks through a turn. A
        version that cannot be read is too old."""
        version = await (
            self._local_version(local_bin)
            if launch_target is None
            else self._remote_version(launch_target, remote_bin or "codex")
        )
        return version is not None and version >= MIN_PARTIAL_FORK_VERSION

    async def _local_version(self, local_bin: str | None) -> tuple[int, ...] | None:
        try:
            path = local_bin or str(_resolve_codex_bin(CodexConfig()))
            key = (path, Path(path).stat().st_mtime_ns)
        except (OSError, FileNotFoundError):
            return None
        if (version := self._local.get(key)) is None:
            # A busy host can fail to answer once, so only an answer is kept.
            if version := await asyncio.to_thread(_ask_version, [path, "--version"]):
                self._local[key] = version
        return version

    async def _remote_version(
        self, launch_target: SshLaunchTargetConfig, remote_bin: str
    ) -> tuple[int, ...] | None:
        key = (launch_target.id, remote_bin)
        now = time.monotonic()
        held = self._remote.get(key)
        if held is not None and now - held.at <= _REMOTE_VERSION_SECONDS:
            return held.version
        # Part of the remote command: after it, the remote shell takes the flag.
        argv = list(launch_target.build_remote_exec_args([remote_bin, "--version"]))
        if version := await asyncio.to_thread(_ask_version, argv):
            self._remote[key] = _ReadVersion(now, version)
        return version


def _ask_version(argv: list[str]) -> tuple[int, ...] | None:
    try:
        completed = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_VERSION_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    match = _VERSION_RE.search(completed.stdout)
    return tuple(int(part) for part in match.groups()) if match else None


def agent_turns(turns: Sequence[Turn]) -> list[AgentTurn]:
    agent: list[AgentTurn] = []
    for turn in turns:
        keys = {turn.id}
        prompts: list[str] = []
        kinds: set[str] = set()
        for item in turn.items:
            root: Any = item.root
            kind = getattr(root, "type", "")
            kinds.add(kind)
            if isinstance(item_id := getattr(root, "id", None), str):
                keys.add(item_id)
            if kind == "userMessage" and (text := user_message_text(root)):
                prompts.append(text)
        started = turn.started_at or turn.completed_at
        agent.append(
            AgentTurn(
                frozenset(keys),
                tuple(prompts),
                compaction=kinds == {_COMPACTION_ITEM},
                at=datetime.fromtimestamp(started, UTC) if started else None,
            )
        )
    return agent


def codex_keys(event: EventRecord) -> Iterable[str]:
    yield from event_keys(event)
    payload = event.metadata.get("payload")
    if isinstance(payload, dict) and isinstance(turn_id := payload.get("turnId"), str):
        yield turn_id


def is_running(turns: Sequence[Turn]) -> bool:
    return bool(turns) and turns[-1].status == TurnStatus.in_progress


def compacted_turns(turns: Sequence[Turn]) -> list[int]:
    return [
        index
        for index, turn in enumerate(turns)
        if any(
            getattr(item.root, "type", "") == _COMPACTION_ITEM for item in turn.items
        )
    ]


def last_compaction(turns: Sequence[Turn]) -> CompactionPoint | None:
    """The last compaction, and what its turn holds after it."""
    for index in range(len(turns) - 1, -1, -1):
        items = [item.root for item in turns[index].items]
        marks = [
            position
            for position, root in enumerate(items)
            if getattr(root, "type", "") == _COMPACTION_ITEM
        ]
        if not marks:
            continue
        after = frozenset(
            item_id
            for root in items[marks[-1] + 1 :]
            if isinstance(item_id := getattr(root, "id", None), str)
        )
        started = turns[index].started_at
        at = datetime.fromtimestamp(started, UTC) if started else None
        return CompactionPoint(index, after=after, at=at)
    return None


class HistoryBase(NamedTuple):
    """Where a rollout's history goes on from."""

    # The thread whose rollout it continues.
    thread_id: str
    # How many of that file's bytes it takes.
    end: int


def history_base(lines: Iterable[bytes]) -> HistoryBase | None:
    """What the rollout with these ``lines`` continues, if anything. From 0.177 a
    thread's own fork writes only what follows, and names the rest in its first
    record. Raises ``RolloutFormatError`` when that record cannot be read.
    Blocking."""
    first = next(iter(lines), b"")
    try:
        # A record from before rollouts had a payload names no thread.
        base = json.loads(first).get("payload", {}).get("history_base")
        if base is None:
            return None
        return HistoryBase(str(base["thread_id"]), int(base["end_byte_offset"]))
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise RolloutFormatError("its first record is not as expected") from exc


def history_lines(
    parts: Sequence[RolloutPart], launch_target: SshLaunchTargetConfig | None
) -> Iterator[bytes]:
    """The lines of a thread's history, from the files that hold it, the oldest
    first. Blocking."""
    for part in parts:
        read = 0
        for line in transcript_lines(part.path, launch_target):
            if part.end is not None and read >= part.end:
                break
            read += len(line)
            yield line
        if part.end is not None and read != part.end:
            raise RolloutFormatError("the thread it continues does not reach there")


def read_items(
    parts: Sequence[RolloutPart],
    launch_target: SshLaunchTargetConfig | None,
    turn_ids: Sequence[str] | None,
) -> tuple[dict[str, Any], ...]:
    """``carried_items`` of the thread's history, on its host. Blocking."""
    return carried_items(history_lines(parts, launch_target), turn_ids)


def carried_items(
    lines: Iterable[bytes], turn_ids: Sequence[str] | None
) -> tuple[dict[str, Any], ...]:
    """What the model was told and answered in the turns ``turn_ids``, as
    ``thread/inject_items`` takes it: without the ids their thread gave them.
    ``None`` asks for what stands before the first turn, the items a thread was
    given."""
    wanted = frozenset(turn_ids or ())
    found: set[str] = set()
    items: list[dict[str, Any]] = []
    taking = turn_ids is None
    for line in lines:
        try:
            record = json.loads(line)
            kind, payload = record["type"], record["payload"]
            if not isinstance(payload, dict):
                raise TypeError
        except (ValueError, TypeError, KeyError):
            # The last line of a running thread may still be being written.
            if not line.endswith(b"\n"):
                break
            raise RolloutFormatError("a record is not as expected") from None
        if kind == "event_msg" and payload.get("type") == "task_started":
            if turn_ids is None:
                break
            turn_id = payload.get("turn_id")
            taking = turn_id in wanted
            if taking:
                found.add(str(turn_id))
        elif taking and kind == "compacted":
            raise RolloutFormatError("a turn holds a compaction")
        elif taking and kind == "response_item":
            if item := _carried(payload):
                items.append(item)
    if found != wanted:
        raise RolloutFormatError("a turn of the conversation is not in it")
    if not items:
        raise RolloutFormatError("it holds no message to copy")
    return tuple(items)


def _carried(item: dict[str, Any]) -> dict[str, Any] | None:
    kind = str(item.get("type"))
    if kind in _LEFT_ITEMS:
        return None
    if kind not in _CARRIED_ITEMS:
        raise RolloutFormatError(f"it holds an item of kind {kind!r}")
    if kind == "message" and _is_codex_context(item):
        return None
    return {key: value for key, value in item.items() if key != "id"}


def _is_codex_context(message: dict[str, Any]) -> bool:
    """Whether Codex wrote the message itself to describe the session: its new
    thread writes its own."""
    role = message.get("role")
    if role != "user":
        return role in ("developer", "system")
    # What the human sent, shell commands among it, stays.
    passthrough = message.get("internal_chat_message_metadata_passthrough")
    if isinstance(passthrough, dict) and (
        kinds := passthrough.get("content_item_kinds")
    ):
        return all(str(kind).startswith(_CONTEXT_KINDS) for kind in kinds)
    # Before the kinds were recorded, only the text says.
    content = message.get("content")
    first = content[0] if isinstance(content, list) and content else None
    text = first.get("text") if isinstance(first, dict) else None
    return isinstance(text, str) and text.startswith("<environment_context>")


def read_summary(
    parts: Sequence[RolloutPart], launch_target: SshLaunchTargetConfig | None
) -> CompactionSummary | None:
    """What the thread's last compaction wrote, from the files that hold its
    history. Blocking."""
    record = None
    try:
        for part in reversed(parts):
            record = (
                last_compacted(part.path, limit=part.end)
                if launch_target is None
                else RemoteTranscriptFilesystem(launch_target).last_compacted(
                    part.path, part.end
                )
            )
            if record is not None:
                break
    except (OSError, TranscriptUnavailableError):
        return None
    if record is None or not isinstance(message := record.get("message"), str):
        return None
    _, handoff, summary = message.partition(_HANDOFF_END)
    if not (text := (summary if handoff else message).strip()):
        return None
    return CompactionSummary(text, _keeps_messages(record, message))


def _keeps_messages(record: dict[str, Any], summary: str) -> bool:
    """Whether a ``compacted`` record keeps messages besides its ``summary``,
    which it holds as a message too."""
    return any(
        isinstance(item, dict)
        and item.get("type") == "message"
        and not _is_codex_context(item)
        and _message_text(item) != summary
        for item in record.get("replacement_history") or ()
    )


def _message_text(message: dict[str, Any]) -> str:
    return "".join(
        str(part.get("text") or "")
        for part in message.get("content") or ()
        if isinstance(part, dict)
    )
