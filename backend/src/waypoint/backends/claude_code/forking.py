"""Forking part of a Claude conversation, for both of Claude's interfaces.

A cut is a copy of the transcript's first bytes, beside it under a new thread id,
which either interface then resumes.
"""

import asyncio
import posixpath
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from waypoint.backends.base import BackendPlugin, ForkPlan
from waypoint.backends.claude_code.session_folder import launch_folder
from waypoint.backends.claude_code.transcript_turns import (
    ClaudeTranscript,
    prompt_matches,
    scan_transcript,
)
from waypoint.backends.claude_tty.byte_source import (
    find_local_transcript,
    resolve_remote_config_root,
)
from waypoint.backends.transcript_fs_remote import RemoteTranscriptFilesystem
from waypoint.backends.transcript_fs_remote_script import (
    TranscriptFormatError,
    copy_prefix,
    copy_range,
    last_compaction,
)
from waypoint.backends.transcripts import TranscriptUnavailableError
from waypoint.fork_points import (
    CompactionCommand,
    CompactionPoint,
    event_keys,
    map_events,
    refused,
)
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.schemas import (
    EventRecord,
    ForkAtCompaction,
    ForkBefore,
    ForkCompactionOption,
    ForkEnd,
    ForkFromCompaction,
    ForkFromMessage,
    ForkMessagesOption,
    ForkOptions,
    ForkThrough,
    SessionRecord,
    SessionStatus,
)

if TYPE_CHECKING:
    from waypoint.runtime import SessionRuntime

# In ``transport_state``: the first event of the conversation a ``/clear`` began.
CONVERSATION_FROM_KEY = "conversation_from_sequence"
_COMPACTION = CompactionCommand("/compact", "Context compacted")
_RUNNING = frozenset(
    {SessionStatus.RUNNING, SessionStatus.STARTING, SessionStatus.WAITING_INPUT}
)


@dataclass(frozen=True)
class ClaudeCut:
    """What of the transcript the copy holds: its bytes from ``start`` to
    ``end``, ``None`` for all that follows."""

    end: int | None
    start: int = 0


@dataclass(frozen=True)
class TranscriptFile:
    """A session's transcript, on this host or on its launch target."""

    path: str
    launch_target: SshLaunchTargetConfig | None

    def lines(self) -> Iterator[bytes]:
        if self.launch_target is None:
            with Path(self.path).open("rb") as handle:
                yield from handle
            return
        yield from RemoteTranscriptFilesystem(self.launch_target).lines(self.path)

    def last_compaction(self) -> str | None:
        if self.launch_target is None:
            return last_compaction(self.path)
        return RemoteTranscriptFilesystem(self.launch_target).last_compaction(self.path)

    def copy_as(self, thread_id: str, cut: ClaudeCut) -> "TranscriptFile":
        """Write what ``cut`` takes as ``thread_id``'s transcript."""
        end = -1 if cut.end is None else cut.end
        if self.launch_target is None:
            path = str(Path(self.path).parent / f"{thread_id}.jsonl")
            if cut.start:
                copy_range(self.path, path, cut.start, end)
            else:
                copy_prefix(self.path, path, end)
        else:
            path = posixpath.join(posixpath.dirname(self.path), f"{thread_id}.jsonl")
            fs = RemoteTranscriptFilesystem(self.launch_target)
            if cut.start:
                fs.copy_range(self.path, path, cut.start, end)
            else:
                fs.copy_prefix(self.path, path, end)
        return TranscriptFile(path, self.launch_target)

    def remove(self) -> None:
        if self.launch_target is None:
            Path(self.path).unlink(missing_ok=True)
        else:
            RemoteTranscriptFilesystem(self.launch_target).remove(self.path)


def locate_transcript(
    runtime: "SessionRuntime",
    session: SessionRecord,
    plugin: BackendPlugin,
    config_dir: str | None,
) -> TranscriptFile | None:
    """The transcript of the thread ``session`` runs. Blocking."""
    thread_id = session.transport_state.get("thread_id")
    if not isinstance(thread_id, str) or not thread_id:
        return None
    launch_target = (
        runtime._find_launch_target(session.launch_target_id)
        if session.launch_target_id
        else None
    )
    if launch_target is None:
        if session.launch_target_id:
            return None
        found = find_local_transcript(session.cwd, thread_id, config_dir)
        return None if found is None else TranscriptFile(str(found), None)
    fs = RemoteTranscriptFilesystem(launch_target)
    root = resolve_remote_config_root(config_dir, launch_folder(session), fs)
    matches = fs.glob_artifacts(session, plugin, root)
    return TranscriptFile(matches[0], launch_target) if len(matches) == 1 else None


async def fork_options(
    runtime: "SessionRuntime",
    session: SessionRecord,
    plugin: BackendPlugin,
    config_dir: str | None,
) -> ForkOptions:
    from_sequence = session.transport_state.get(CONVERSATION_FROM_KEY)
    options = ForkOptions(
        messages=ForkMessagesOption(
            from_sequence=from_sequence if isinstance(from_sequence, int) else 1,
            start=True,
        )
    )
    try:
        stamp = await asyncio.to_thread(
            _last_compaction, runtime, session, plugin, config_dir
        )
    except (OSError, TranscriptUnavailableError):
        return options
    if stamp is not None:
        options.compaction = ForkCompactionOption(at=stamp or None)
    return options


def _last_compaction(
    runtime: "SessionRuntime",
    session: SessionRecord,
    plugin: BackendPlugin,
    config_dir: str | None,
) -> str | None:
    transcript = locate_transcript(runtime, session, plugin, config_dir)
    return None if transcript is None else transcript.last_compaction()


def _claude_keys(event: EventRecord) -> Iterable[str]:
    yield from event_keys(event)
    notification = event.metadata.get("task_notification")
    if isinstance(notification, dict) and isinstance(
        found := notification.get("id"), str
    ):
        yield found


async def plan_fork(
    runtime: "SessionRuntime",
    session: SessionRecord,
    start: ForkFromCompaction | ForkFromMessage | None,
    end: ForkEnd | None,
    plugin: BackendPlugin,
    config_dir: str | None,
) -> ForkPlan:
    return await asyncio.to_thread(
        _plan, runtime, session, start, end, plugin, config_dir
    )


def _plan(
    runtime: "SessionRuntime",
    session: SessionRecord,
    start: ForkFromCompaction | ForkFromMessage | None,
    end: ForkEnd | None,
    plugin: BackendPlugin,
    config_dir: str | None,
) -> ForkPlan:
    scanned = _scan(runtime, session, plugin, config_dir)
    if scanned is None:
        raise refused("the conversation's transcript cannot be read")
    turn_map = map_events(
        runtime.storage.list_events(session.id),
        scanned.turns,
        compaction=_COMPACTION,
        matches=prompt_matches,
        keys_of=_claude_keys,
    )
    compaction = scanned.compactions[-1] if scanned.compactions else None
    if compaction is None and (
        isinstance(start, ForkFromCompaction) or isinstance(end, ForkAtCompaction)
    ):
        raise refused("the conversation has no compaction")
    point = (
        None
        if compaction is None
        else CompactionPoint(
            compaction.turn,
            compaction.kept,
            compaction.kept_prompts,
            compaction.after,
        )
    )
    cut: ClaudeCut | None = None
    end_turn: int | None = None
    message: str | None = None
    positions: list[int] = []
    if isinstance(end, ForkThrough | ForkBefore):
        running = session.status in _RUNNING and not session.awaiting_answer
        end_turn = turn_map.turns_through(end, running=running)
        if end_turn < 0 and start is None:
            return ForkPlan(kind="nothing")
        positions = turn_map.through(end_turn)
        message = turn_map.opening_message(end_turn, positions)
        if end_turn >= 0:
            cut = ClaudeCut(scanned.ends[end_turn])
    if isinstance(start, ForkFromMessage):
        if isinstance(end, ForkAtCompaction):
            assert compaction is not None
            end_turn = compaction.turn
            cut = ClaudeCut(compaction.end)
        last = len(scanned.turns) - 1 if end_turn is None else end_turn
        first = turn_map.turn_from(
            start.sequence,
            end_turn=last,
            compacted=[made.turn for made in scanned.compactions],
        )
        positions = turn_map.between(first, last)
        if first:
            # From the byte after the turn before, to the end the fork has.
            cut = ClaudeCut(cut.end if cut else None, scanned.ends[first - 1])
        return ForkPlan(
            kind="message",
            sequences=turn_map.sequences(positions),
            cut=cut,
            from_message=turn_map.opening_message(first, positions),
            through_message=message,
        )
    at_compaction = isinstance(end, ForkAtCompaction) or turn_map.ends_at(
        end_turn, point
    )
    if at_compaction:
        message = None
    if start is None:
        if isinstance(end, ForkAtCompaction):
            assert compaction is not None and point is not None
            positions = turn_map.until_compaction(point, _claude_keys)
            cut = ClaudeCut(compaction.end)
        return ForkPlan(
            kind="through",
            sequences=turn_map.sequences(positions),
            cut=cut,
            through_message=message,
            to_compaction=at_compaction,
        )
    assert compaction is not None and point is not None
    if isinstance(end, ForkAtCompaction):
        positions = turn_map.kept_tail(
            compaction.kept, compaction.kept_prompts, prompt_matches
        )
        cut = ClaudeCut(compaction.end)
    else:
        positions = turn_map.from_compaction(
            point, _claude_keys, end_turn=end_turn, matches=prompt_matches
        )
    return ForkPlan(
        kind="compaction",
        sequences=turn_map.sequences(positions),
        cut=cut,
        through_message=message,
        to_compaction=at_compaction,
        summary=compaction.summary,
        compacted_at=compaction.at,
    )


def _scan(
    runtime: "SessionRuntime",
    session: SessionRecord,
    plugin: BackendPlugin,
    config_dir: str | None,
) -> ClaudeTranscript | None:
    try:
        transcript = locate_transcript(runtime, session, plugin, config_dir)
        return None if transcript is None else scan_transcript(transcript.lines())
    except (OSError, TranscriptUnavailableError):
        return None


async def compaction_summary(
    runtime: "SessionRuntime",
    session: SessionRecord,
    plugin: BackendPlugin,
    config_dir: str | None,
) -> str | None:
    scanned = await asyncio.to_thread(_scan, runtime, session, plugin, config_dir)
    if scanned is None or not scanned.compactions:
        return None
    return scanned.compactions[-1].summary


async def write_cut(
    runtime: "SessionRuntime",
    session: SessionRecord,
    plugin: BackendPlugin,
    config_dir: str | None,
    thread_id: str,
    cut: ClaudeCut,
) -> TranscriptFile:
    """Write ``thread_id``'s transcript as ``session``'s up to ``cut``. A copy
    that was begun is removed if the call is cancelled."""

    def write() -> TranscriptFile:
        transcript = locate_transcript(runtime, session, plugin, config_dir)
        if transcript is None:
            raise TranscriptUnavailableError("the conversation's transcript is gone")
        return transcript.copy_as(thread_id, cut)

    writing = asyncio.ensure_future(asyncio.to_thread(write))
    try:
        return await asyncio.shield(writing)
    except asyncio.CancelledError:
        copy = await writing
        await asyncio.to_thread(copy.remove)
        raise
    except TranscriptFormatError as exc:
        raise refused(format_refusal(str(exc))) from exc
    except (OSError, TranscriptUnavailableError) as exc:
        raise refused(f"cannot copy the conversation's transcript: {exc}") from exc


def format_refusal(why: str) -> str:
    return (
        "cannot start a fork at that message: the transcript is not as Waypoint "
        f"knows it ({why}), which a newer Claude Code may have changed"
    )


def carried_state(session: SessionRecord) -> dict[str, int]:
    """What a cut fork keeps of where its conversation began."""
    value = session.transport_state.get(CONVERSATION_FROM_KEY)
    return {CONVERSATION_FROM_KEY: value} if isinstance(value, int) else {}
