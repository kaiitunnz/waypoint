"""Which transcripts continue a Claude thread as a copy, and the chain to follow.

Claude copies a thread when a resume meets another account (the owner dialog)
and when a terminal ``/branch`` runs. The copy is a new transcript whose
``derived-from`` lineage names the thread it came from; the process writes only
the copy afterwards.
"""

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import NamedTuple, Protocol

from waypoint.backends.transcript_fs_remote import CopyCandidate
from waypoint.backends.transcript_fs_remote_script import FOLLOWED_COPY_VIAS

# Bounds on a walk over copies of copies.
_MAX_DEPTH = 8
_MAX_COPIES = 64


class CopyRead(NamedTuple):
    """How a tailer reads the copy a session moved onto: ``thread`` is the copy,
    ``earlier`` the copies passed through to reach it, whose own records come
    first, and ``quiet_history`` sets no session status from what is on disk when
    it is first read."""

    thread: str
    earlier: tuple[str, ...] = ()
    quiet_history: bool = False


@dataclass
class CopyWatch:
    """What a tailer's checks of its process's thread have settled."""

    # Candidates whose lineage was not written yet: when to look again, and the
    # wait after that.
    retry: dict[str, tuple[float, float]] = field(default_factory=dict)
    # Candidates that are not copies to follow, for as long as the tailer lives.
    rejected: set[str] = field(default_factory=set)


class CopyLookup(Protocol):
    def find_copy_successors(self, parent_thread_id: str) -> list[CopyCandidate]: ...


def copy_hops(
    lineage: Sequence[tuple[str, str]], thread_id: str, tip: str
) -> list[str]:
    """The copies from ``thread_id`` to ``tip`` (``tip`` last) by ``tip``'s
    lineage, or ``[]`` when ``tip`` is not reached from ``thread_id`` by followed
    edges alone."""
    ancestors = list(dict.fromkeys(entry for entry, _ in lineage))
    if thread_id not in ancestors:
        return []
    chain = ancestors[ancestors.index(thread_id) :]
    followed = {entry for entry, via in lineage if via in FOLLOWED_COPY_VIAS}
    if not all(entry in followed for entry in chain):
        return []
    return [*chain[1:], tip]


async def newest_copy_hops(
    source: CopyLookup, thread_id: str, owned: Callable[[str], bool]
) -> list[str]:
    """The copies to follow from ``thread_id``, or ``[]`` to stay on it.

    Walks the copies of the thread, and of each copy in turn, and takes the path
    to the most recently written of them. Each is written after its parent, so
    one found always outranks the thread it came from. A thread another Waypoint
    session owns is not a copy to follow. ``owned`` runs on the caller's thread.
    """
    best: list[str] = []
    best_mtime = float("-inf")
    seen = {thread_id}
    frontier: list[tuple[str, list[str]]] = [(thread_id, [])]
    while frontier and len(seen) <= _MAX_COPIES:
        parent, path = frontier.pop(0)
        if len(path) >= _MAX_DEPTH:
            continue
        for copy in await asyncio.to_thread(source.find_copy_successors, parent):
            if copy.id in seen or owned(copy.id):
                continue
            seen.add(copy.id)
            hops = [*path, copy.id]
            if copy.mtime > best_mtime:
                best, best_mtime = hops, copy.mtime
            frontier.append((copy.id, hops))
    return best
