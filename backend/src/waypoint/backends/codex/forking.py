"""Forking part of a Codex thread.

``thread/fork`` takes the last turn the fork keeps from Codex 0.143.0 on, and an
older app server ignores it and forks the whole thread, so the binary that will
run the fork is asked its version first and the fork is read back after.
"""

import asyncio
import logging
import re
import subprocess
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from openai_codex.client import CodexConfig, _resolve_codex_bin
from openai_codex.generated.v2_all import Turn, TurnStatus

from waypoint.backends.codex.history import user_message_text
from waypoint.backends.transcript_fs_remote import RemoteTranscriptFilesystem
from waypoint.backends.transcript_fs_remote_script import compacted_message
from waypoint.backends.transcripts import TranscriptUnavailableError
from waypoint.fork_points import AgentTurn, CompactionPoint, event_keys
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.schemas import EventRecord

log = logging.getLogger(__name__)

MIN_PARTIAL_FORK_VERSION = (0, 143, 0)
_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_VERSION_TIMEOUT_SECONDS = 15.0
# How long a launch target's version is taken as read.
_REMOTE_VERSION_SECONDS = 300.0
# What Codex writes before a compaction's summary, addressed to the next model.
_HANDOFF_END = "to assist with your own analysis:"
_COMPACTION_ITEM = "contextCompaction"


@dataclass(frozen=True)
class CodexCut:
    """The last turn the fork keeps."""

    turn_id: str


class CodexVersions:
    """The version each Codex binary reports, asked until it answers, once per
    build of it."""

    def __init__(self) -> None:
        self._local: dict[tuple[str, int], tuple[int, ...]] = {}
        self._remote: dict[tuple[str, str], tuple[float, tuple[int, ...]]] = {}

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
            if version := await asyncio.to_thread(_ask_version, [path]):
                self._local[key] = version
        return version

    async def _remote_version(
        self, launch_target: SshLaunchTargetConfig, remote_bin: str
    ) -> tuple[int, ...] | None:
        key = (launch_target.id, remote_bin)
        now = time.monotonic()
        held = self._remote.get(key)
        if held is not None and now - held[0] <= _REMOTE_VERSION_SECONDS:
            return held[1]
        argv = list(launch_target.build_remote_exec_args([remote_bin]))
        if version := await asyncio.to_thread(_ask_version, argv):
            self._remote[key] = (now, version)
        return version


def _ask_version(argv: list[str]) -> tuple[int, ...] | None:
    try:
        completed = subprocess.run(
            [*argv, "--version"],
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
        return CompactionPoint(index, after=after)
    return None


def read_summary(
    rollout: str, launch_target: SshLaunchTargetConfig | None
) -> str | None:
    """The summary of the thread's last compaction, from its rollout. Blocking."""
    try:
        message = (
            compacted_message(rollout)
            if launch_target is None
            else RemoteTranscriptFilesystem(launch_target).compacted_message(rollout)
        )
    except (OSError, TranscriptUnavailableError):
        return None
    if message is None:
        return None
    _, handoff, summary = message.partition(_HANDOFF_END)
    return (summary if handoff else message).strip() or None
