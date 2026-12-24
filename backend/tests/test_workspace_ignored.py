import asyncio

import pytest

from waypoint.workspace_ignored import MAX_WORKSPACES, IgnoredListingCache
from waypoint.workspace_preview import WalkResult

HERE = (None, "/repo")


class _Lister:
    """Counts listings, each held until released."""

    def __init__(self) -> None:
        self.started = 0
        self.running = 0
        self.most_running = 0
        self.gates: list[asyncio.Future[WalkResult]] = []

    async def __call__(self) -> WalkResult:
        self.started += 1
        self.running += 1
        self.most_running = max(self.most_running, self.running)
        gate: asyncio.Future[WalkResult] = asyncio.get_running_loop().create_future()
        self.gates.append(gate)
        try:
            return await gate
        finally:
            self.running -= 1

    def finish(self, *paths: str) -> None:
        self.gates[-1].set_result({"paths": list(paths), "truncated": False})

    def fail(self) -> None:
        self.gates[-1].set_exception(OSError("host is gone"))


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def test_requests_with_one_key_share_a_listing() -> None:
    cache, lister = IgnoredListingCache(), _Lister()

    first = asyncio.create_task(cache.get(HERE, "a", lister))
    second = asyncio.create_task(cache.get(HERE, "a", lister))
    await _settle()
    lister.finish("one")

    assert (await first)["paths"] == ["one"]
    assert (await second)["paths"] == ["one"]
    assert (await cache.get(HERE, "a", lister))["paths"] == ["one"]
    assert lister.started == 1


async def test_a_new_key_lists_again_after_the_running_listing() -> None:
    cache, lister = IgnoredListingCache(), _Lister()

    old = asyncio.create_task(cache.get(HERE, "a", lister))
    await _settle()
    new = asyncio.create_task(cache.get(HERE, "b", lister))
    await _settle()
    assert lister.started == 1

    lister.finish("old")
    await _settle()
    lister.finish("new")

    assert (await old)["paths"] == ["old"]
    assert (await new)["paths"] == ["new"]
    assert lister.most_running == 1
    # The newer listing also serves the older key.
    assert (await cache.get(HERE, "a", lister))["paths"] == ["new"]
    assert lister.started == 2


async def test_an_older_listings_failure_is_not_a_newer_requests() -> None:
    cache, lister = IgnoredListingCache(), _Lister()

    old = asyncio.create_task(cache.get(HERE, "a", lister))
    await _settle()
    waiting = [asyncio.create_task(cache.get(HERE, "b", lister)) for _ in range(2)]
    await _settle()
    lister.fail()
    await _settle()
    lister.finish("fresh")

    with pytest.raises(OSError):
        await old
    assert [(await task)["paths"] for task in waiting] == [["fresh"], ["fresh"]]
    assert lister.started == 2


async def test_a_failed_listing_is_retried_by_a_new_key_only() -> None:
    cache, lister = IgnoredListingCache(), _Lister()

    first = asyncio.create_task(cache.get(HERE, "a", lister))
    await _settle()
    lister.fail()
    with pytest.raises(OSError):
        await first
    with pytest.raises(OSError):
        await cache.get(HERE, "a", lister)
    assert lister.started == 1

    retry = asyncio.create_task(cache.get(HERE, "b", lister))
    await _settle()
    lister.finish("back")
    assert (await retry)["paths"] == ["back"]


async def test_a_cancelled_request_leaves_the_listing_running() -> None:
    cache, lister = IgnoredListingCache(), _Lister()

    gone = asyncio.create_task(cache.get(HERE, "a", lister))
    await _settle()
    gone.cancel()
    await _settle()
    staying = asyncio.create_task(cache.get(HERE, "a", lister))
    await _settle()
    lister.finish("kept")

    assert (await staying)["paths"] == ["kept"]
    assert lister.started == 1


async def test_without_a_key_every_request_lists() -> None:
    cache, lister = IgnoredListingCache(), _Lister()

    for round_ in range(2):
        task = asyncio.create_task(cache.get(HERE, "", lister))
        await _settle()
        lister.finish(str(round_))
        assert (await task)["paths"] == [str(round_)]


async def test_one_path_on_two_targets_is_two_workspaces() -> None:
    cache, lister = IgnoredListingCache(), _Lister()

    here = asyncio.create_task(cache.get(HERE, "a", lister))
    await _settle()
    lister.finish("local")
    there = asyncio.create_task(cache.get(("devbox", "/repo"), "a", lister))
    await _settle()
    lister.finish("remote")

    assert (await here)["paths"] == ["local"]
    assert (await there)["paths"] == ["remote"]


async def test_a_running_listing_is_not_dropped_to_make_room() -> None:
    cache, lister = IgnoredListingCache(), _Lister()

    running = asyncio.create_task(cache.get(HERE, "a", lister))
    await _settle()
    held = lister.gates[-1]
    for index in range(MAX_WORKSPACES):
        task = asyncio.create_task(cache.get((None, f"/repo-{index}"), "a", lister))
        await _settle()
        lister.finish()
        await task
    again = asyncio.create_task(cache.get(HERE, "a", lister))
    await _settle()

    assert lister.started == MAX_WORKSPACES + 1
    held.set_result({"paths": ["kept"], "truncated": False})
    assert (await running)["paths"] == ["kept"]
    assert (await again)["paths"] == ["kept"]


async def test_only_a_few_workspaces_are_kept() -> None:
    cache, lister = IgnoredListingCache(), _Lister()

    async def list_one(name: str) -> None:
        task = asyncio.create_task(cache.get((None, name), "a", lister))
        await _settle()
        if not task.done():
            lister.finish(name)
        await task

    for index in range(MAX_WORKSPACES + 1):
        await list_one(f"/repo-{index}")
    await list_one(f"/repo-{MAX_WORKSPACES}")
    assert lister.started == MAX_WORKSPACES + 1
    await list_one("/repo-0")
    assert lister.started == MAX_WORKSPACES + 2
