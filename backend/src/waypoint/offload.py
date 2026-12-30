"""Threads of their own for blocking work a person waits on: a streaming turn can
hold a thread of the default executor until it ends."""

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any

# Reads of what is stored.
_READS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="waypoint-read")
# What a delete leaves to do, which can take minutes and must not hold up reads.
_CLEANUP = ThreadPoolExecutor(max_workers=2, thread_name_prefix="waypoint-cleanup")


async def run_read[T](work: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    return await _run(_READS, partial(work, *args, **kwargs))


async def run_cleanup[T](work: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    return await _run(_CLEANUP, partial(work, *args, **kwargs))


async def _run[T](pool: ThreadPoolExecutor, work: Callable[[], T]) -> T:
    return await asyncio.get_running_loop().run_in_executor(pool, work)
