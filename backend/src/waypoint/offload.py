"""Threads for stored reads and delete cleanup, apart from the default executor,
where a streaming turn holds a thread until it ends."""

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any

# What a request for stored data waits on: reading it, encoding it, and saving
# the pictures its rows hold.
_READS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="waypoint-read")
# What a delete leaves to do, which can take minutes and must not hold up reads.
_CLEANUP = ThreadPoolExecutor(max_workers=2, thread_name_prefix="waypoint-cleanup")


async def run_read[T](work: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    return await _run(_READS, partial(work, *args, **kwargs))


async def run_cleanup[T](work: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    return await _run(_CLEANUP, partial(work, *args, **kwargs))


async def _run[T](pool: ThreadPoolExecutor, work: Callable[[], T]) -> T:
    return await asyncio.get_running_loop().run_in_executor(pool, work)
