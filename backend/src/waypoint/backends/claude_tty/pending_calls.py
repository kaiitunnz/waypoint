"""Which tool calls are waiting on a Claude TUI session's permission dialogs.

The TUI has no structured approval channel, so a dialog read off the pane is
matched against calls recorded elsewhere. :class:`TranscriptCalls` reads them
from the session's main and subagent transcripts, ``hook_calls`` from the
requests Claude's own permission hook filed, and ``call_source`` joins the two.
"""

import json
import threading
from collections.abc import Container
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from waypoint.backends.claude_code.normalize import iter_content_blocks
from waypoint.backends.claude_tty.byte_source import (
    SubagentListing,
    SubagentTranscript,
    TranscriptTreeReader,
)

# What is first read of a transcript. A pending call's own record has to fit in it.
_FIRST_WINDOW = 4 * 1024 * 1024
# The most read to catch a followed transcript up; further behind, its end is
# read afresh. Large enough for any single record, such as an image result.
_GAP_LIMIT = 16 * 1024 * 1024


@dataclass(frozen=True)
class PendingCall:
    """A tool call with no result yet."""

    # Claude's id for the call; None for one only the hook has reported.
    tool_use_id: str | None
    name: str
    input: dict[str, Any]
    cwd: str | None = None
    # The transcript it was read from; None for the main one.
    transcript: str | None = None
    # The session host's home directory, which a dialog prints as ``~``.
    home: str | None = None
    # When Claude made the call, by the session host's clock. A record written
    # late keeps this time.
    made_at: float | None = None
    # The hook's file for the request, where it filed one.
    request_file: str | None = None
    # Whether the look that named the call also confirmed it, as ``call_match``
    # decides.
    confirmed: bool = False

    @property
    def key(self) -> str:
        """What the call is known by from the first time it is seen."""
        return self.request_file or self.tool_use_id or ""

    @property
    def filed(self) -> bool:
        """Whether Claude's hook filed the request. Only a filed one can confirm
        an ask: a transcript record can be of another call than the one asking."""
        return self.request_file is not None

    def known_as(self, ids: Container[str]) -> bool:
        """Whether either of the call's names is in ``ids``."""
        return self.key in ids or (
            self.tool_use_id is not None and self.tool_use_id in ids
        )

    def same_request(self, other: "PendingCall") -> bool:
        """Whether the two are one request, by either of its names."""
        return self.key == other.key or (
            self.tool_use_id is not None and self.tool_use_id == other.tool_use_id
        )

    def same_call(self, other: "PendingCall") -> bool:
        """Whether the two ask for the same thing of one thread, as a call's
        record and its filed request do."""
        return (self.transcript, self.name, self.input) == (
            other.transcript,
            other.name,
            other.input,
        )


def _records(data: bytes) -> list[dict[str, Any]]:
    records = []
    for line in data.split(b"\n"):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _timestamp(record: dict[str, Any]) -> float | None:
    try:
        return datetime.fromisoformat(str(record.get("timestamp"))).timestamp()
    except ValueError:
        return None


def _message(record: dict[str, Any]) -> dict[str, Any]:
    message = record.get("message")
    return message if isinstance(message, dict) else {}


class _Unresolved:
    """The unresolved tool calls of a transcript's latest assistant message, from
    its records fed in order.

    Every call gets a result before the next message, so an earlier message's
    unresolved call will never run. A new prompt or an interrupt ends them all.
    """

    def __init__(self, transcript: str | None) -> None:
        self._transcript = transcript
        self._message_id: str | None = None
        self._calls: dict[str, PendingCall] = {}
        # When the transcript last moved past its earlier calls, by a new
        # message, a prompt or an interrupt.
        self.moved_on: float | None = None

    @property
    def calls(self) -> list[PendingCall]:
        return list(self._calls.values())

    def feed(self, data: bytes) -> None:
        for record in _records(data):
            kind = record.get("type")
            if kind not in ("assistant", "user"):
                continue
            message = _message(record)
            blocks = iter_content_blocks(message.get("content"))
            if kind == "assistant":
                current = str(message.get("id") or "")
                if current != self._message_id:
                    # The first message read may be the rest of one begun in
                    # another file, as after ``/clear``.
                    if self._message_id is not None:
                        self._move_on(record)
                    self._message_id = current
                for block in blocks:
                    tool_use_id = str(block.get("id") or "")
                    if block.get("type") != "tool_use" or not tool_use_id:
                        continue
                    tool_input = block.get("input")
                    cwd = record.get("cwd")
                    self._calls[tool_use_id] = PendingCall(
                        tool_use_id=tool_use_id,
                        name=str(block.get("name") or ""),
                        input=tool_input if isinstance(tool_input, dict) else {},
                        cwd=cwd if isinstance(cwd, str) else None,
                        transcript=self._transcript,
                        made_at=_timestamp(record),
                    )
                continue
            results = [b for b in blocks if b.get("type") == "tool_result"]
            for block in results:
                self._calls.pop(str(block.get("tool_use_id") or ""), None)
            if not results and not record.get("isMeta"):
                self._move_on(record)

    def _move_on(self, record: dict[str, Any]) -> None:
        self._calls = {}
        if (at := _timestamp(record)) is not None:
            self.moved_on = at


class _Followed:
    """One transcript's unresolved calls, kept current by reading only what was
    appended to it."""

    def __init__(self, transcript: str | None) -> None:
        self._transcript = transcript
        self._unresolved = _Unresolved(transcript)
        self._identity: tuple[int, int] | None = None
        # The end of the last whole record read.
        self._offset = 0
        # The listed size and modification time last read at, for a listed file.
        self.version: tuple[int, int] | None = None

    @property
    def calls(self) -> list[PendingCall]:
        return self._unresolved.calls

    @property
    def moved_on(self) -> float | None:
        return self._unresolved.moved_on

    def read(self, reader: TranscriptTreeReader, path: str) -> bool:
        """Take in what was appended. False when the file can't be read."""
        if self._identity is not None:
            chunk = reader.read_range(path, self._offset, _GAP_LIMIT)
            if (
                chunk is not None
                and chunk.identity == self._identity
                and self._offset <= chunk.size <= self._offset + len(chunk.data)
            ):
                self._take(chunk.data)
                return True
        return self.restart(reader, path)

    def restart(self, reader: TranscriptTreeReader, path: str) -> bool:
        """Read the file's end afresh: on first sight, when it was replaced or
        grew too far, and when a catch-up read failed. A slow link can fail a
        large read every time, so it must not be repeated."""
        if (size := reader.file_size(path)) is None:
            return False
        start = max(0, size - _FIRST_WINDOW)
        if (chunk := reader.read_range(path, start, _FIRST_WINDOW)) is None:
            return False
        # A window starting past the head begins mid-record.
        skip = (chunk.data.find(b"\n") + 1 or len(chunk.data)) if start else 0
        self._unresolved = _Unresolved(self._transcript)
        self._identity = chunk.identity
        self._offset = start + skip
        self._take(chunk.data[skip:])
        return True

    def _take(self, data: bytes) -> None:
        # An unterminated last line is still being written: it is read again.
        whole = data[: data.rfind(b"\n") + 1]
        self._unresolved.feed(whole)
        self._offset += len(whole)


class TranscriptCalls:
    """Candidates from the session's transcripts."""

    def __init__(self, reader: TranscriptTreeReader) -> None:
        self._reader = reader
        self._main = _Followed(None)
        # By path. A session can hold hundreds of subagent transcripts.
        self._subagents: dict[str, _Followed] = {}
        # A poll and a reply's check can look at once, each from its own thread.
        self._lock = threading.Lock()

    def list_subagents(self) -> list[SubagentTranscript] | None:
        return self._reader.list_subagents()

    def candidates(
        self, agent: str | None, subagents: SubagentListing
    ) -> list[PendingCall] | None:
        """The transcripts' pending calls of ``agent``, oldest first; None when
        they can't all be read. ``subagents`` lists the subagent transcripts."""
        with self._lock:
            calls = self._pending(agent, subagents)
        if not calls:
            return calls
        home = self._reader.home_dir()
        return [replace(call, home=home) for call in calls]

    def _pending(
        self, agent: str | None, list_subagents: SubagentListing
    ) -> list[PendingCall] | None:
        if agent is None:
            path = self._reader.transcript_file()
            if path is None or not self._main.read(self._reader, path):
                return None
            return self._main.calls
        if (subagents := list_subagents()) is None:
            return None
        calls: list[PendingCall] = []
        for subagent in subagents:
            if not subagent.may_be_asking(agent):
                continue
            followed = self._follow(subagent.path)
            if followed.version != subagent.version:
                # A transcript only grows; one that changed otherwise was rewritten.
                rewritten = (
                    followed.version is not None
                    and subagent.version[0] <= followed.version[0]
                )
                read = followed.restart if rewritten else followed.read
                if not read(self._reader, subagent.path):
                    return None
                followed.version = subagent.version
            calls += followed.calls
        return calls

    def _follow(self, path: str) -> _Followed:
        if (followed := self._subagents.get(path)) is None:
            followed = self._subagents[path] = _Followed(path)
        return followed

    def is_resolved(self, call: PendingCall) -> bool:
        """The call has a result, or the transcript has moved past it."""
        with self._lock:
            followed = self._read_thread(call.transcript)
            return followed is not None and call.tool_use_id not in {
                c.tool_use_id for c in followed.calls
            }

    def may_be_waiting(self, transcript: str | None, tool: str, asked: float) -> bool:
        """Whether a request of ``tool`` asked at ``asked``, by the session
        host's clock, may still wait in the thread of ``transcript``, None for
        the main one.

        It may while that transcript holds a call of the tool made by then with no
        result, or can't be read; a later call is not the request's own. A
        subagent's call can be recorded after its request is filed, so its
        transcript also has to have moved past its calls since.
        """
        with self._lock:
            if (followed := self._read_thread(transcript)) is None:
                return True
            if any(
                call.name == tool and (call.made_at is None or call.made_at <= asked)
                for call in followed.calls
            ):
                return True
            if transcript is None:
                return False
            return followed.moved_on is None or followed.moved_on <= asked

    def _read_thread(self, transcript: str | None) -> _Followed | None:
        """The thread's transcript, read up to now; None when it can't be. The
        lock is held."""
        if transcript is None:
            followed, path = self._main, self._reader.transcript_file()
        else:
            followed, path = self._follow(transcript), transcript
        if path is None or not followed.read(self._reader, path):
            return None
        return followed
