"""A repeated request is carried out once."""

import asyncio

import pytest

from waypoint.request_once import RequestOnce


async def test_a_repeat_of_a_run_or_done_request_is_not_carried_out_again() -> None:
    once: RequestOnce[int] = RequestOnce()
    gate = asyncio.Event()
    calls: list[int] = []

    async def call() -> int:
        calls.append(1)
        await gate.wait()
        return len(calls)

    first = asyncio.create_task(once.run("s", "a", call))
    second = asyncio.create_task(once.run("s", "a", call))
    await asyncio.sleep(0)
    gate.set()

    assert (await first, await second, await once.run("s", "a", call)) == (1, 1, 1)
    assert await once.run("s", "b", call) == 2
    assert await once.run("other", "a", call) == 3


async def test_a_failed_request_runs_again_and_none_without_an_id_is_shared() -> None:
    once: RequestOnce[str] = RequestOnce()
    outcomes: list[RuntimeError | str] = [RuntimeError("no"), "sent"]

    async def call() -> str:
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    with pytest.raises(RuntimeError):
        await once.run("s", "a", call)
    assert await once.run("s", "a", call) == "sent"

    count = 0

    async def again() -> str:
        nonlocal count
        count += 1
        return str(count)

    assert [await once.run("s", None, again) for _ in range(2)] == ["1", "2"]


async def test_a_caller_that_goes_away_leaves_the_request_running() -> None:
    once: RequestOnce[str] = RequestOnce()
    gate = asyncio.Event()
    done: list[str] = []

    async def call() -> str:
        await gate.wait()
        done.append("done")
        return "done"

    caller = asyncio.create_task(once.run("s", "a", call))
    await asyncio.sleep(0)
    caller.cancel()
    gate.set()

    assert await once.run("s", "a", call) == "done"
    assert done == ["done"]


async def test_only_the_latest_requests_are_remembered() -> None:
    once: RequestOnce[int] = RequestOnce(limit=2)
    calls: list[int] = []

    async def call() -> int:
        calls.append(1)
        return len(calls)

    for client_id in ("a", "b", "c"):
        await once.run("s", client_id, call)

    assert await once.run("s", "c", call) == 3
    assert await once.run("s", "a", call) == 4
