"""The calls Claude's ``PermissionRequest`` hook filed, joined to the transcripts'.

The hook files each request as Claude is about to ask it, so the request is there
when the dialog is, with the input Claude will run. A transcript record of the
same call is often written only once the dialog is answered.

The two are read as one set of candidates, and ``call_match`` names a call only
when every candidate the dialog fits is the same call, so a request and a record
that disagree while both fit leave the dialog unnamed. The hook's folder is the
session user's to write, as its transcripts are: a forged request beside the
real one makes the two disagree.
"""

import json
import posixpath
import threading
import time
from collections import deque
from collections.abc import Callable, Container
from dataclasses import replace
from typing import Any, NamedTuple

from waypoint.backends.claude_tty.approval_hook import (
    REQUEST_LIMIT,
    REQUEST_SUFFIX,
    REQUESTS_FOLDER,
)
from waypoint.backends.claude_tty.byte_source import (
    Absent,
    SubagentTranscript,
    TranscriptTreeReader,
)
from waypoint.backends.claude_tty.pending_calls import PendingCall, TranscriptCalls

# How long before an empty composer was last seen a request has to be filed to be
# taken as answered. The hook files a request just before its dialog is drawn.
_AGE_MARGIN = 2.0
# Answered calls remembered until their other record appears.
_ANSWERED_LIMIT = 16
# A tool whose popup is a question, not a permission request.
_QUESTION_TOOL = "AskUserQuestion"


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
        # When the pane last showed an empty composer, by this host's clock.
        self.clear_at: float | None = None
        # The session host's clock less this one's, as of the last listing.
        self._offset = 0.0
        # A poll and a reply's check can look at once, each from its own thread.
        self._lock = threading.Lock()

    def host_now(self) -> float:
        """The session host's clock, which the requests' times are by, as the last
        listing told it; this host's before one."""
        return time.time() + self._offset

    def pending(self, agent: str | None) -> list[PendingCall] | None:
        """The requests waiting from ``agent``, oldest first; None when they
        can't all be read, since a partial set could make one look like the
        only one. A launch without the hook has none."""
        with self._lock:
            return self._pending(agent)

    def _pending(self, agent: str | None) -> list[PendingCall] | None:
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
            stale = [n for n, at in made.items() if at < oldest]
            self._reader.remove_files([posixpath.join(requests, n) for n in stale])
            for name in stale:
                del made[name]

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
                    subagents = self._reader.list_subagents()
                if subagents is None:
                    return None
                subagent = next(
                    (
                        s
                        for s in subagents
                        if posixpath.basename(s.path) == f"agent-{agent_id}.jsonl"
                    ),
                    None,
                )
                if subagent is None:
                    return None
                if subagent.finished or agent not in (
                    subagent.agent_type,
                    subagent.name,
                ):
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
            or record.get("tool_name") == _QUESTION_TOOL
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

    def empty(self) -> None:
        """Remove every file of the launch's requests folder."""
        if (folder := self._folder()) is None:
            return
        requests = posixpath.join(folder, REQUESTS_FOLDER)
        if listing := self._reader.list_folder(requests):
            self.remove([posixpath.join(requests, f.name) for f in listing.files])


class _Answered(NamedTuple):
    """An answered call known from one side only, whose counterpart is to be
    excluded when it appears."""

    call: PendingCall
    # When it was answered, by the session host's clock.
    at: float

    def is_counterpart(self, other: PendingCall) -> bool:
        """Whether ``other`` is the answered call seen from the other side: the
        same call, made before the answer. A later one asks anew."""
        return _same_call(self.call, other) and (
            other.made_at is None or other.made_at <= self.at
        )


def _same_call(one: PendingCall, other: PendingCall) -> bool:
    return (one.transcript, one.name, one.input) == (
        other.transcript,
        other.name,
        other.input,
    )


class CombinedCalls:
    """The transcripts' pending calls and the hook's filed requests, as one
    :class:`CallSource`."""

    def __init__(self, transcript: TranscriptCalls, hooks: HookCalls) -> None:
        self._transcript = transcript
        self._hooks = hooks
        # Whether the last look read all of both sources.
        self._readable = True
        # Answered calls whose other side is still to appear.
        self._answered: deque[_Answered] = deque(maxlen=_ANSWERED_LIMIT)
        # Request files of answered calls, still to remove.
        self._doomed: set[str] = set()
        # Ids of records that turned out to be answered calls'.
        self._gone: set[str] = set()
        # A poll and a reply's check can look at once, each from its own thread.
        self._lock = threading.Lock()

    def candidates(
        self, agent: str | None, excluded: Container[str] = ()
    ) -> list[PendingCall]:
        self.flush()
        records = self._transcript.candidates(agent)
        filed = self._hooks.pending(agent)
        with self._lock:
            self._readable = records is not None and filed is not None
            records = [
                c
                for c in records or ()
                if not c.known_as(excluded) and not c.known_as(self._gone)
            ]
            # Without all of the hook's requests, the transcripts alone.
            if filed is None:
                return records
            filed = [c for c in filed if not c.known_as(excluded)]
            records, filed = self._drop_counterparts(records, filed)
        self.flush()
        combined = []
        unpaired = list(records)
        for request in filed:
            record = next((r for r in unpaired if _same_call(r, request)), None)
            if record is not None:
                unpaired.remove(record)
                request = replace(request, tool_use_id=record.tool_use_id)
            combined.append(request)
        return combined + unpaired

    def _drop_counterparts(
        self, records: list[PendingCall], filed: list[PendingCall]
    ) -> tuple[list[PendingCall], list[PendingCall]]:
        """Both lists without the counterparts of answered calls."""
        for answered in list(self._answered):
            side = filed if answered.call.request_file is None else records
            found = next((c for c in side if answered.is_counterpart(c)), None)
            if found is None:
                continue
            self._answered.remove(answered)
            side.remove(found)
            if found.request_file is not None:
                self._doomed.add(found.request_file)
            elif found.tool_use_id is not None:
                self._gone.add(found.tool_use_id)
        return records, filed

    def flush(self) -> None:
        """Remove the answered calls' files. Blocking."""
        with self._lock:
            doomed, self._doomed = sorted(self._doomed), set()
        if doomed:
            self._hooks.remove(doomed)

    def is_resolved(self, call: PendingCall) -> bool:
        return call.tool_use_id is not None and self._transcript.is_resolved(call)

    def readable(self) -> bool:
        return self._readable

    def consume(self, call: PendingCall) -> None:
        with self._lock:
            if call.request_file is not None:
                self._doomed.add(call.request_file)
            if call.request_file is None or call.tool_use_id is None:
                self._answered.append(_Answered(call, self._hooks.host_now()))

    def host_now(self) -> float:
        return self._hooks.host_now()

    def note_clear(self, at: float) -> None:
        self._hooks.clear_at = at

    def discard_requests(self) -> None:
        self.flush()
        self._hooks.empty()
