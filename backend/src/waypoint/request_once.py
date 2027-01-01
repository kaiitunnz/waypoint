"""Requests a client may repeat after losing the answer, each carried out once."""

import asyncio
from collections import OrderedDict
from collections.abc import Callable, Coroutine
from typing import Any


class RequestOnce[T]:
    """Keeps the run of each recent request by its key. A repeat of one still
    running or done gets its outcome; one that failed may run again."""

    def __init__(self, limit: int = 500) -> None:
        self._limit = limit
        self._runs: OrderedDict[tuple[str, str], asyncio.Task[T]] = OrderedDict()

    async def run(
        self,
        session_id: str,
        client_id: str | None,
        call: Callable[[], Coroutine[Any, Any, T]],
    ) -> T:
        if client_id is None:
            return await call()
        key = (session_id, client_id)
        task = self._runs.get(key)
        if task is None:
            task = asyncio.create_task(call())
            self._runs[key] = task
            task.add_done_callback(lambda done: self._forget_failed(key, done))
            while len(self._runs) > self._limit:
                self._runs.popitem(last=False)
        # A caller that goes away does not stop what it asked for.
        return await asyncio.shield(task)

    def _forget_failed(self, key: tuple[str, str], task: asyncio.Task[T]) -> None:
        failed = task.cancelled() or task.exception() is not None
        if failed and self._runs.get(key) is task:
            del self._runs[key]
