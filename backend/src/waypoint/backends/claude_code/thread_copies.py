"""Which transcripts continue a Claude thread as a copy, and the chain to follow.

Claude copies a thread when a resume meets another account (the owner dialog)
and when a terminal ``/branch`` runs. The copy is a new transcript whose
``derived-from`` lineage names the thread it came from; the process writes only
the copy afterwards.
"""

import asyncio
import time
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, NamedTuple, Protocol, Self, runtime_checkable

from waypoint.backends.transcript_fs_remote_script import FOLLOWED_COPY_VIAS
from waypoint.schemas import SessionRecord

# The most copies a walk over copies of copies visits.
_MAX_COPIES = 64
# The first wait before a copy whose lineage is not written yet is asked about again.
_RETRY_SECONDS = 2.0
# The wait doubles up to this cap, then the copy is given up.
_RETRY_CAP_SECONDS = 60.0


class Hop(NamedTuple):
    """A copy in a chain of them."""

    thread: str
    # Where its own records start, when the lookup that found it saw that.
    boundary: int | None = None


class CopyRead(NamedTuple):
    """The copy a session's tailer starts on."""

    thread: str
    # Copies passed through to reach ``thread``; their own records come first.
    earlier: tuple[Hop, ...] = ()
    # Whether the records already on disk set no session status.
    quiet_history: bool = False
    # Where ``thread``'s own records start, when a lookup saw that.
    boundary: int | None = None

    @classmethod
    def through(cls, hops: Sequence[Hop], quiet_history: bool = False) -> Self | None:
        """The copy ending ``hops``, or ``None`` for no hops."""
        if not hops:
            return None
        tip = hops[-1]
        return cls(tip.thread, tuple(hops[:-1]), quiet_history, tip.boundary)


class Retry(NamedTuple):
    # Monotonic time before which the candidate is not asked about again.
    at: float
    # The wait after that one.
    wait: float


@dataclass
class CopyWatch:
    # Candidates whose lineage was not written yet.
    retry: dict[str, Retry] = field(default_factory=dict)
    # Candidates that are not copies to follow, for as long as the tailer lives.
    rejected: set[str] = field(default_factory=set)

    def reject(self, thread: str) -> None:
        self.rejected.add(thread)

    def skips(self, thread: str, now: float) -> bool:
        return thread in self.rejected or (
            (retry := self.retry.get(thread)) is not None and now < retry.at
        )

    def defer(self, thread: str, now: float) -> None:
        """Ask about ``thread`` again after a longer wait, or give it up once the
        wait has reached its cap."""
        if (retry := self.retry.get(thread)) is None:
            wait = _RETRY_SECONDS
        elif retry.wait >= _RETRY_CAP_SECONDS:
            self.reject(thread)
            return
        else:
            wait = min(retry.wait * 2, _RETRY_CAP_SECONDS)
        self.retry[thread] = Retry(now + wait, wait)


@dataclass(frozen=True)
class ThreadLineage:
    """What a transcript's head and own ``derived-from`` records say about its copying."""

    # Whether it begins with copied records: ``False`` once its first conversation
    # record is not one, ``None`` while its head shows neither.
    copied: bool | None
    # The ``(thread id, via)`` entries of its ``derived-from`` record under its own
    # id; ``None`` when it wrote none, or when ``copied`` is ``False``.
    lineage: tuple[tuple[str, str], ...] | None
    # Where its own records start, when the read that found the lineage saw that.
    boundary: int | None = None


@dataclass(frozen=True)
class CopyCandidate:
    """A transcript that continues another thread's conversation as a copy."""

    id: str
    mtime: float
    # Where its own records start, when the read that found it saw that.
    boundary: int | None = None


def _offset(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def thread_lineage_from(payload: dict[str, Any]) -> ThreadLineage | None:
    """Read a ``thread_lineage`` result, as the script emits it."""
    if not payload.get("found"):
        return None
    raw = payload.get("lineage")
    lineage = None
    if isinstance(raw, list):
        lineage = tuple(
            (entry[0], entry[1] if isinstance(entry[1], str) else "")
            for entry in raw
            if isinstance(entry, list | tuple)
            and len(entry) == 2
            and isinstance(entry[0], str)
        )
    copied = payload.get("copied")
    return ThreadLineage(
        copied if isinstance(copied, bool) else None,
        lineage,
        _offset(payload.get("boundary")),
    )


def copy_candidates_from(items: Any) -> list[CopyCandidate]:
    """Read a ``copies`` list, as the script emits it."""
    if not isinstance(items, list):
        return []
    return [
        CopyCandidate(item["id"], float(item["mtime"]), _offset(item.get("boundary")))
        for item in items
        if isinstance(item, dict)
        and isinstance(item.get("id"), str)
        and isinstance(item.get("mtime"), int | float)
    ]


class CopyLookup(Protocol):
    def find_copy_successors(self, parent_thread_id: str) -> list[CopyCandidate]:
        """The copies of ``parent_thread_id``. Never raises."""
        ...


@runtime_checkable
class LiveCopySource(CopyLookup, Protocol):
    """A copy source on the host the claude process runs on."""

    def thread_lineage(self, thread_id: str) -> ThreadLineage | None:
        """The lineage ``thread_id``'s transcript records for itself; ``None`` when
        there is no such transcript. Never raises."""
        ...

    def live_thread_id(self, pid: int, pane: str | None) -> str | None:
        """The thread the claude process ``pid`` in tmux pane ``pane`` is writing
        now. Never raises."""
        ...


class OwnedThreads:
    """Whether a thread is the one another Waypoint session runs on, so not this
    one's to follow. Reads the sessions on first use."""

    def __init__(
        self, sessions: Callable[[], Iterable[SessionRecord]], session_id: str
    ) -> None:
        self._sessions = sessions
        self._session_id = session_id
        self._threads: set[str] | None = None

    def __call__(self, thread_id: str) -> bool:
        if self._threads is None:
            self._threads = {
                thread
                for other in self._sessions()
                if other.id != self._session_id
                and isinstance(thread := other.transport_state.get("thread_id"), str)
            }
        return thread_id in self._threads


def copy_hops(
    lineage: Sequence[tuple[str, str]],
    thread_id: str,
    tip: str,
    boundary: int | None = None,
) -> list[Hop]:
    """The copies from ``thread_id`` to ``tip`` (``tip`` last, starting its own
    records at ``boundary``) by ``tip``'s lineage, or ``[]`` when ``tip`` is not
    reached from ``thread_id`` by followed edges alone."""
    # The CLI adds a ``compact`` edge from the tip to itself.
    ancestors = list(dict.fromkeys(entry for entry, _ in lineage if entry != tip))
    if thread_id not in ancestors:
        return []
    chain = ancestors[ancestors.index(thread_id) :]
    followed = {entry for entry, via in lineage if via in FOLLOWED_COPY_VIAS}
    if not followed.issuperset(chain):
        return []
    return [*(Hop(thread) for thread in chain[1:]), Hop(tip, boundary)]


async def process_hops(
    source: LiveCopySource,
    parent: str,
    pid: int,
    pane: str | None,
    watch: CopyWatch,
    owned: Callable[[str], bool],
) -> list[Hop]:
    """The copies the session's claude process has moved through, by its registry
    entry and the lineage, or ``[]``. ``watch`` spaces out repeat lookups of one
    candidate."""
    live = await asyncio.to_thread(source.live_thread_id, pid, pane)
    if live is None or live == parent:
        return []
    now = time.monotonic()
    if watch.skips(live, now):
        return []
    found = await asyncio.to_thread(source.thread_lineage, live)
    if found is None or (found.lineage is None and found.copied is not False):
        # The copy's lineage is written a moment after the copy, so ask again.
        watch.defer(live, now)
        return []
    hops = copy_hops(found.lineage or (), parent, live, found.boundary)
    if not hops or any(owned(hop.thread) for hop in hops):
        watch.reject(live)
        return []
    return hops


async def newest_copy_hops(
    source: CopyLookup, thread_id: str, owned: Callable[[str], bool]
) -> list[Hop]:
    """The copies to follow from ``thread_id``, or ``[]`` to stay on it.

    Walks the copies of the thread, and of each copy in turn, and takes the path
    to the most recently written of them. Each is written after its parent, so
    one found always outranks the thread it came from. A thread another Waypoint
    session owns is not a copy to follow. ``owned`` runs on the caller's thread.
    """
    best: list[Hop] = []
    best_mtime = float("-inf")
    seen = {thread_id}
    frontier: deque[tuple[str, list[Hop]]] = deque([(thread_id, [])])
    while frontier and len(seen) <= _MAX_COPIES:
        parent, path = frontier.popleft()
        for copy in await asyncio.to_thread(source.find_copy_successors, parent):
            if copy.id in seen or owned(copy.id):
                continue
            seen.add(copy.id)
            hops = [*path, Hop(copy.id, copy.boundary)]
            if copy.mtime > best_mtime:
                best, best_mtime = hops, copy.mtime
            frontier.append((copy.id, hops))
    return best
