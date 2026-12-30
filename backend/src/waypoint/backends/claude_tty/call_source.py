"""Where a Claude TUI dialog's call is looked up.

:class:`CombinedCalls` reads the transcripts' pending calls and the permission
hook's filed requests as one set of candidates, and ``call_match`` names a call
only when every candidate the dialog fits is the same call. Only a filed request
can confirm the ask it is named for (:attr:`PendingCall.filed`), and only where
no other of its tool waits: the transcripts can name a call, give a request its
id and tell that it was answered. The hook's folder is the session user's to
write, as its transcripts are: a forged request beside the real one makes two
wait.
"""

import threading
from collections import deque
from collections.abc import Container
from dataclasses import replace
from functools import cache
from typing import NamedTuple, Protocol

from waypoint.backends.claude_tty.hook_calls import HookCalls
from waypoint.backends.claude_tty.pending_calls import PendingCall, TranscriptCalls

# Answered calls remembered until their other record appears.
_ANSWERED_LIMIT = 16


class CallSource(Protocol):
    """The candidates of a session's dialogs. No method raises.

    What is relied on of the calls a source returns. ``request_file`` is set for
    a request the agent itself filed, and only such a call can confirm an ask;
    every filed request waiting is returned, or none, since one left out could
    let its rival be confirmed. ``transcript`` groups calls that prompt in
    submission order: of identical calls of one transcript the oldest is named.
    ``home`` is set wherever a dialog may print the call's path under ``~``.
    ``made_at`` says when Claude made them, by the session host's clock: after a
    request answered unnamed, only calls made before the answer, as ``host_now``
    told it, are excluded, and one without ``made_at`` counts as made before it,
    so a source that leaves it unset has every similar call excluded.
    """

    def candidates(
        self, agent: str | None, excluded: Container[str] = ()
    ) -> list[PendingCall]:
        """Pending calls a dialog may be asking about, oldest first.

        ``agent`` is the subagent a dialog names, None for the main thread. A set
        of calls that can't all be read is left out, since a partial one could
        make a call look like the only one; a source with several sets returns
        the others and is not ``readable``. ``excluded`` are names of calls that
        cannot be asking, which a source may use to tell two records apart.
        """
        ...

    def is_resolved(self, call: PendingCall) -> bool:
        """Whether ``call`` has a result by now."""
        ...

    def may_be_waiting(self, call: PendingCall) -> bool:
        """Whether ``call``'s request may still wait, by the transcript of its
        thread. An empty input box answers no such request. Blocking."""
        ...

    def readable(self) -> bool:
        """Whether the last ``candidates`` look read everything the source has."""
        ...

    def consume(self, call: PendingCall) -> None:
        """Note that ``call``'s request was answered."""
        ...

    def host_now(self) -> float:
        """The session host's clock as far as the source knows it: this host's
        where nothing has told it otherwise."""
        ...

    def note_clear(self, at: float) -> None:
        """Note that the input box has shown no request since ``at`` (this host's
        clock): one filed before it is answered, unless it may be waiting by the
        transcript of its thread."""
        ...

    def flush(self) -> None:
        """Remove what answered requests left behind. Blocking."""
        ...

    def discard_requests(self) -> None:
        """Remove what every request left behind: the pane is gone. Blocking."""
        ...


class _Answered(NamedTuple):
    """An answered call known from one side only, whose counterpart is to be
    excluded when it appears."""

    call: PendingCall
    # When it was answered, by the session host's clock.
    at: float

    def is_counterpart(self, other: PendingCall) -> bool:
        """Whether ``other`` is the answered call seen from the other side: the
        same call, made before the answer. A later one asks anew."""
        return self.call.same_call(other) and (
            other.made_at is None or other.made_at <= self.at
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
        # One listing for both sources, made when either first asks. The hook's
        # requests are read first, so it is no older than they are.
        subagents = cache(self._transcript.list_subagents)
        filed = self._hooks.pending(agent, subagents, self._transcript.may_be_waiting)
        records = self._transcript.candidates(agent, subagents)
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
            self._drop_counterparts(records, filed)
        self.flush()
        combined = []
        unpaired = records.copy()
        for request in filed:
            record = next((r for r in unpaired if r.same_call(request)), None)
            if record is not None:
                unpaired.remove(record)
                request = replace(request, tool_use_id=record.tool_use_id)
            combined.append(request)
        return combined + unpaired

    def _drop_counterparts(
        self, records: list[PendingCall], filed: list[PendingCall]
    ) -> None:
        """Take the counterparts of answered calls out of both lists."""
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

    def flush(self) -> None:
        """Remove the answered calls' files. Blocking."""
        with self._lock:
            doomed, self._doomed = sorted(self._doomed), set()
        if doomed:
            self._hooks.remove(doomed)

    def is_resolved(self, call: PendingCall) -> bool:
        return call.tool_use_id is not None and self._transcript.is_resolved(call)

    def may_be_waiting(self, call: PendingCall) -> bool:
        return self._transcript.may_be_waiting(
            call.transcript, call.name, call.made_at or 0.0
        )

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
        self._hooks.discard_all()
