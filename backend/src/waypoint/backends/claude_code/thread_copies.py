"""Which transcripts continue a Claude thread as a copy, and the chain to follow.

Claude copies a thread when a resume meets another account (the owner dialog)
and when a terminal ``/branch`` runs. The copy is a new transcript whose
``derived-from`` lineage names the thread it came from; the process writes only
the copy afterwards.
"""

import asyncio
from collections.abc import Callable, Sequence
from typing import Protocol

from waypoint.backends.transcript_fs_remote import CopyCandidate, ThreadLineage
from waypoint.backends.transcript_fs_remote_script import copy_parent

# Bounds on a walk over copies of copies.
_MAX_DEPTH = 8
_MAX_COPIES = 64


class CopyLookup(Protocol):
    def thread_lineage(self, thread_id: str) -> ThreadLineage | None: ...

    def find_copy_successors(self, parent_thread_id: str) -> list[CopyCandidate]: ...


def copy_hops(
    lineage: Sequence[tuple[str, str]], thread_id: str, tip: str
) -> list[str]:
    """The copies from ``thread_id`` to ``tip`` (``tip`` last), by ``tip``'s
    lineage, or ``[]`` when ``tip`` is not a copy descending from ``thread_id``."""
    if copy_parent(lineage) is None:
        return []
    ancestors = list(dict.fromkeys(entry for entry, _ in lineage))
    if thread_id not in ancestors:
        return []
    return [*ancestors[ancestors.index(thread_id) + 1 :], tip]


async def newest_copy_hops(
    source: CopyLookup, thread_id: str, owned: Callable[[str], bool]
) -> list[str]:
    """The copies to follow from ``thread_id``, or ``[]`` to stay on it.

    Walks the copies of the thread, and of each copy in turn, and takes the path
    to the most recently written of them. The thread itself counts: one written
    after its copies stays. A thread another Waypoint session owns is not a copy
    to follow. ``owned`` runs on the caller's thread.
    """
    found = await asyncio.to_thread(source.thread_lineage, thread_id)
    if found is None:
        return []
    best, best_mtime = [], found.mtime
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
