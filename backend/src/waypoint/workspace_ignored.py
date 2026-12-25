"""Cache of the gitignored-file listings behind the workspace search.

Listing takes seconds, so requests that carry the same ``key`` share one
listing of a workspace, and a new key lists it again. A workspace never has two
listings running at once.
"""

import asyncio
import itertools
from collections import OrderedDict
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from waypoint.workspace_preview import WalkResult

# A workspace is its launch target and directory.
type Workspace = tuple[str | None, str]

# Listings kept, the least recently asked for dropped first; a running one is
# never dropped.
MAX_WORKSPACES = 8
# First sightings of keys kept; a forgotten key costs one more listing.
MAX_KEYS = 256


@dataclass(frozen=True)
class _Listing:
    started: int
    """Order of this listing's start among all key sightings and starts."""
    task: asyncio.Task[WalkResult]
    """The listing itself, running or done."""


class IgnoredListingCache:
    def __init__(self) -> None:
        # Orders key sightings and listing starts against each other.
        self._clock = itertools.count()
        # The latest listing of each workspace.
        self._listings: OrderedDict[Workspace, _Listing] = OrderedDict()
        # When each workspace first saw each key.
        self._keys: OrderedDict[tuple[Workspace, str], int] = OrderedDict()

    async def get(
        self,
        workspace: Workspace,
        key: str,
        lister: Callable[[], Coroutine[Any, Any, WalkResult]],
    ) -> WalkResult:
        """The listing of ``workspace`` started since ``key`` was first seen.

        A failed listing is kept like any other, so that only a new key retries
        it. An empty key is always new.
        """
        since = self._first_seen(workspace, key)
        while True:
            current = self._listings.get(workspace)
            if current is not None and current.started >= since:
                break
            if current is None or current.task.done():
                current = self._start(workspace, lister)
                break
            # An older listing's failure is not this request's.
            await asyncio.wait([current.task])
        self._listings.move_to_end(workspace)
        return await asyncio.shield(current.task)

    def _first_seen(self, workspace: Workspace, key: str) -> int:
        if not key:
            return next(self._clock)
        seen = self._keys.get((workspace, key))
        if seen is None:
            seen = self._keys[(workspace, key)] = next(self._clock)
            while len(self._keys) > MAX_KEYS:
                self._keys.popitem(last=False)
        self._keys.move_to_end((workspace, key))
        return seen

    def _start(
        self,
        workspace: Workspace,
        lister: Callable[[], Coroutine[Any, Any, WalkResult]],
    ) -> _Listing:
        task = asyncio.create_task(lister())
        # Retrieve a failure that no waiter is left to see.
        task.add_done_callback(lambda done: done.cancelled() or done.exception())
        listing = self._listings[workspace] = _Listing(next(self._clock), task)
        self._trim()
        return listing

    def _trim(self) -> None:
        for workspace, listing in list(self._listings.items()):
            if len(self._listings) <= MAX_WORKSPACES:
                return
            if listing.task.done():
                del self._listings[workspace]
