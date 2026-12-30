"""Threads for stored reads and delete cleanup, apart from the default executor,
where a streaming turn holds a thread until it ends."""

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any

# Serving what is stored: reading and encoding it.
_READS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="waypoint-read")
# What a delete leaves to do, which can take minutes and must not hold up reads.
_CLEANUP = ThreadPoolExecutor(max_workers=2, thread_name_prefix="waypoint-cleanup")


async def run_read[T](work: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    return await _run(_READS, partial(work, *args, **kwargs))


async def run_cleanup[T](work: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    # Shielded: a cancelled request would drop work still queued, and nothing
    # takes a removed session's files up again.
    return await asyncio.shield(_run(_CLEANUP, partial(work, *args, **kwargs)))


async def _run[T](pool: ThreadPoolExecutor, work: Callable[[], T]) -> T:
    return await asyncio.get_running_loop().run_in_executor(pool, work)
