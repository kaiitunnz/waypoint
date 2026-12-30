"""The calls Claude's ``PermissionRequest`` hook filed.

The hook files each request as Claude is about to ask it, so the request is there
when the dialog is, with the input Claude will run. A transcript record of the
same call is often written only once the dialog is answered.
"""

import json
import posixpath
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any, NamedTuple

from waypoint.backends.claude_tty.approval_hook import (
    REQUEST_KEEP,
    REQUEST_LIMIT,
    REQUEST_SUFFIX,
    REQUESTS_FOLDER,
)
from waypoint.backends.claude_tty.byte_source import (
    Absent,
    SubagentListing,
    SubagentTranscript,
    TranscriptTreeReader,
)
from waypoint.backends.claude_tty.pending_calls import PendingCall
from waypoint.questions import ASK_USER_QUESTION_TOOL

# How long before the pane was seen to show no request one has to be filed to be
# taken as answered. The hook files a request just before its dialog is drawn.
_AGE_MARGIN = 2.0


# Whether a request of a tool, asked at a time by the session host's clock, may
# still wait in the thread of a transcript, None for the main one.
type MayBeWaiting = Callable[[str | None, str, float], bool]


def _subagent_of(
    agent_id: Any, subagents: list[SubagentTranscript] | None
) -> SubagentTranscript | None:
    name = f"agent-{agent_id}.jsonl"
    return next(
        (s for s in subagents or () if posixpath.basename(s.path) == name), None
    )


def _named_transcript(record: dict[str, Any], agent_id: Any) -> str | None:
    """Where the subagent's transcript lies under the conversation its request
    names. A background subagent lives on through ``/clear``, and the new
    conversation does not list it."""
    if not isinstance(named := record.get("transcript_path"), str):
        return None
    return posixpath.join(
        named.removesuffix(".jsonl"), "subagents", f"agent-{agent_id}.jsonl"
    )


class _Filed(NamedTuple):
    """A request file as read."""

    # Its size and modification time when read.
    version: tuple[int, int]
    # The request; None for one that is not a call a dialog asks about.
    record: dict[str, Any] | None


class HookCalls:
    """Candidates from the requests folder of the session's current launch."""

    def __init__(
        self, reader: TranscriptTreeReader, folder: Callable[[], str | None]
    ) -> None:
        self._reader = reader
        self._folder = folder
        # By file name.
        self._filed: dict[str, _Filed] = {}
        # Since when the pane has shown no request, as last noted, by this host's
        # clock.
        self.clear_at: float | None = None
        # The session host's clock less this one's, as of the last listing.
        self._offset = 0.0
        # A poll and a reply's check can look at once, each from its own thread.
        self._lock = threading.Lock()

    def host_now(self) -> float:
        """The session host's clock, which the requests' times are by, as the last
        listing told it; this host's before one."""
        return time.time() + self._offset

    def pending(
        self,
        agent: str | None,
        subagents: SubagentListing,
        may_be_waiting: MayBeWaiting,
    ) -> list[PendingCall] | None:
        """The requests waiting from ``agent``, oldest first; None when they
        can't all be read or may not all be there, since a partial set could make
        one look like the only one. A launch without the hook has none.
        ``subagents`` lists the subagent transcripts, and ``may_be_waiting``
        tells by them whether an old request still waits."""
        with self._lock:
            return self._pending(agent, subagents, may_be_waiting)

    def _pending(
        self,
        agent: str | None,
        list_subagents: SubagentListing,
        may_be_waiting: MayBeWaiting,
    ) -> list[PendingCall] | None:
        if (folder := self._folder()) is None:
            return []
        requests = posixpath.join(folder, REQUESTS_FOLDER)
        if (listing := self._reader.list_folder(requests)) is None:
            return None
        self._offset = listing.now - time.time()
        files = {
            entry.name: (entry.size, entry.mtime_ns)
            for entry in listing.files
            if entry.name.endswith(REQUEST_SUFFIX)
        }
        self._filed = {name: f for name, f in self._filed.items() if name in files}
        made = {name: mtime_ns / 1e9 for name, (_, mtime_ns) in files.items()}
        if (clear_at := self.clear_at) is not None:
            oldest = clear_at + self._offset - _AGE_MARGIN
            stale = [
                name
                for name, at in made.items()
                if at < oldest
                and not self._still_waiting(
                    posixpath.join(requests, name),
                    name,
                    files[name],
                    at,
                    list_subagents,
                    may_be_waiting,
                )
            ]
            self._reader.remove_files([posixpath.join(requests, n) for n in stale])
            for name in stale:
                del made[name]
        # A folder as full as the hook lets it get may have dropped a request.
        if len(made) >= REQUEST_KEEP:
            return None

        calls: list[PendingCall] = []
        subagents: list[SubagentTranscript] | None = None
        for name in sorted(made, key=made.__getitem__):
            path = posixpath.join(requests, name)
            if (filed := self._read(path, name, files[name])) is None:
                return None
            if (record := filed.record) is None:
                continue
            transcript = None
            if (agent_id := record.get("agent_id")) is not None:
                if agent is None:
                    continue
                if subagents is None:
                    subagents = list_subagents()
                if (subagent := _subagent_of(agent_id, subagents)) is None:
                    return None
                if not subagent.may_be_asking(agent):
                    continue
                transcript = subagent.path
            elif agent is not None:
                continue
            cwd = record.get("cwd")
            calls.append(
                PendingCall(
                    tool_use_id=None,
                    name=record["tool_name"],
                    input=record["tool_input"],
                    cwd=cwd if isinstance(cwd, str) else None,
                    transcript=transcript,
                    made_at=made[name],
                    request_file=path,
                )
            )
        if not calls:
            return []
        home = self._reader.home_dir()
        return [replace(call, home=home) for call in calls]

    def _still_waiting(
        self,
        path: str,
        name: str,
        version: tuple[int, int],
        asked: float,
        list_subagents: SubagentListing,
        may_be_waiting: MayBeWaiting,
    ) -> bool:
        """Whether the request in the file may still wait, by the transcript of
        the thread that asked it."""
        if (filed := self._read(path, name, version)) is None:
            return True
        if (record := filed.record) is None:
            return False
        if (agent_id := record.get("agent_id")) is None:
            return may_be_waiting(None, record["tool_name"], asked)
        subagent = _subagent_of(agent_id, list_subagents())
        transcript = subagent.path if subagent else _named_transcript(record, agent_id)
        return transcript is None or may_be_waiting(
            transcript, record["tool_name"], asked
        )

    def _read(self, path: str, name: str, version: tuple[int, int]) -> _Filed | None:
        """The file's request, read again only when it changed; None when it
        can't be read whole."""
        if (filed := self._filed.get(name)) is not None and filed.version == version:
            return filed
        data = self._reader.read_whole(path, REQUEST_LIMIT)
        if data is Absent.ABSENT:
            # Removed since the listing: answered.
            return _Filed(version, None)
        if data is None:
            return None
        try:
            record = json.loads(data)
        except ValueError:
            return None
        if not isinstance(record, dict):
            return None
        if (
            record.get("hook_event_name") != "PermissionRequest"
            or record.get("tool_name") == ASK_USER_QUESTION_TOOL
        ):
            filed = self._filed[name] = _Filed(version, None)
            return filed
        if not isinstance(record.get("tool_name"), str) or not isinstance(
            record.get("tool_input"), dict
        ):
            return None
        filed = self._filed[name] = _Filed(version, record)
        return filed

    def remove(self, paths: list[str]) -> None:
        self._reader.remove_files(paths)

    def discard_all(self) -> None:
        """Remove every file of the launch's requests folder."""
        if (folder := self._folder()) is None:
            return
        requests = posixpath.join(folder, REQUESTS_FOLDER)
        if listing := self._reader.list_folder(requests):
            self.remove([posixpath.join(requests, f.name) for f in listing.files])
