"""The assistant's reset, attach, terminate and reattach run one after another."""

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException

from restore_harness import (
    add_assistant,
    add_session,
    assert_refused,
    assistant_settings,
    gated_restore,
    hang,
    make_runtime,
    noop,
    raising_async,
    started,
    stored,
    stub_launch,
    stub_restores,
    until,
)
from waypoint.asyncio_tasks import cancel_and_wait
from waypoint.backends import get_registry
from waypoint.runtime import SessionRuntime
from waypoint.schemas import SessionRecord, SessionSource, SessionStatus

pytestmark = pytest.mark.usefixtures("quiet_warming")


class Launches:
    """Stands in for the launch of a new assistant thread: each one waits to be
    let through, and then adds an idle assistant or fails."""

    def __init__(
        self, runtime: SessionRuntime, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._runtime = runtime
        self.gates: list[asyncio.Future[bool]] = []
        monkeypatch.setattr(runtime, "_create_assistant_session", self._create)

    async def _create(self, *_args: Any, **_kwargs: Any) -> SessionRecord:
        gate: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self.gates.append(gate)
        name = f"fresh-{len(self.gates)}"
        if not await gate:
            raise RuntimeError("cannot launch")
        add_assistant(self._runtime, name)
        return stored(self._runtime, name)

    async def finish(self, number: int, *, succeeds: bool = True) -> None:
        await until(lambda: len(self.gates) >= number)
        self.gates[number - 1].set_result(succeeds)


def assistant_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **settings: Any
) -> SessionRuntime:
    runtime = make_runtime(tmp_path, **assistant_settings(), **settings)
    add_assistant(runtime)
    runtime.assistant_session_id = "assistant"
    monkeypatch.setattr(
        get_registry().for_transport("codex_app_server"), "terminate_session", noop
    )
    return runtime


def stub_import(
    runtime: SessionRuntime, monkeypatch: pytest.MonkeyPatch, release: asyncio.Event
) -> None:
    async def import_thread(*_args: Any, **_kwargs: Any) -> SessionRecord:
        await release.wait()
        return add_session(runtime, "adopted")

    monkeypatch.setattr(runtime, "import_thread", import_thread)


def assert_one_assistant(
    runtime: SessionRuntime, current: str, *, stopped: set[str]
) -> None:
    assert runtime.assistant_session_id == current
    rows = {session.id: session for session in runtime.storage.list_sessions()}
    assert set(rows) == {current} | stopped
    assert [s.id for s in rows.values() if s.source == SessionSource.ASSISTANT] == [
        current
    ]
    for session_id in stopped:
        assert rows[session_id].status == SessionStatus.EXITED, session_id


async def settle() -> None:
    """Let a call just started run until it waits."""
    for _ in range(20):
        await asyncio.sleep(0)


async def test_two_overlapping_resets_leave_one_assistant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = assistant_runtime(tmp_path, monkeypatch)
    launches = Launches(runtime, monkeypatch)

    first = asyncio.create_task(runtime.reset_assistant())
    second = asyncio.create_task(runtime.reset_assistant())
    await settle()
    for number in (1, 2):
        await launches.finish(number)
    async with asyncio.timeout(5):
        await asyncio.gather(first, second)

    assert_one_assistant(runtime, "fresh-2", stopped={"assistant", "fresh-1"})


async def test_an_attach_during_a_reset_leaves_one_assistant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = assistant_runtime(tmp_path, monkeypatch)
    launches = Launches(runtime, monkeypatch)
    imported = asyncio.Event()
    imported.set()
    stub_import(runtime, monkeypatch, imported)

    reset = asyncio.create_task(runtime.reset_assistant())
    await settle()
    attach = asyncio.create_task(
        runtime.attach_assistant(backend="codex", thread_id="t")
    )
    await settle()
    await launches.finish(1)
    async with asyncio.timeout(5):
        await asyncio.gather(reset, attach)

    assert_one_assistant(runtime, "adopted", stopped={"assistant", "fresh-1"})


async def test_an_import_that_hangs_holds_up_no_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = assistant_runtime(tmp_path, monkeypatch)
    launches = Launches(runtime, monkeypatch)
    monkeypatch.setattr(runtime, "import_thread", hang)

    attach = asyncio.create_task(
        runtime.attach_assistant(backend="codex", thread_id="t")
    )
    await settle()
    reset = asyncio.create_task(runtime.reset_assistant())
    await launches.finish(1)
    async with asyncio.timeout(5):
        await reset
    await cancel_and_wait(attach)

    assert_one_assistant(runtime, "fresh-1", stopped={"assistant"})


async def test_a_terminate_during_a_reset_stops_the_new_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = assistant_runtime(tmp_path, monkeypatch)
    launches = Launches(runtime, monkeypatch)

    reset = asyncio.create_task(runtime.reset_assistant())
    await settle()
    terminate = asyncio.create_task(runtime.terminate_assistant())
    await settle()
    # The terminate waits its turn without stopping the current thread's restore.
    assert not runtime.restores.pauses_delivery("assistant")
    await launches.finish(1)
    async with asyncio.timeout(5):
        _, summary = await asyncio.gather(reset, terminate)

    assert (summary.session_id, summary.status) == ("fresh-1", SessionStatus.EXITED)
    assert_one_assistant(runtime, "fresh-1", stopped={"assistant"})


async def test_a_reset_that_fails_lets_the_next_one_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = assistant_runtime(tmp_path, monkeypatch)
    launches = Launches(runtime, monkeypatch)

    first = asyncio.create_task(runtime.reset_assistant())
    second = asyncio.create_task(runtime.reset_assistant())
    await settle()
    await launches.finish(1, succeeds=False)
    with pytest.raises(RuntimeError):
        await first
    assert stored(runtime, "assistant").source == SessionSource.ASSISTANT
    await launches.finish(2)
    async with asyncio.timeout(5):
        await second

    assert_one_assistant(runtime, "fresh-2", stopped={"assistant"})


async def test_a_reset_whose_launch_hangs_gives_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = assistant_runtime(
        tmp_path, monkeypatch, session_restore_timeout_seconds=0.2
    )
    launched: list[str] = []
    stopped: list[str] = []

    async def create(
        _runtime: SessionRuntime, _request: Any, *, session_id: str, **_kwargs: Any
    ) -> SessionRecord:
        launched.append(session_id)
        add_session(runtime, session_id, status=SessionStatus.STARTING)
        return await hang()

    async def stop(_runtime: SessionRuntime, session: SessionRecord) -> None:
        stopped.append(session.id)

    stub_launch(monkeypatch, "codex_app_server", create)
    monkeypatch.setattr(
        get_registry().for_transport("codex_app_server"), "terminate_session", stop
    )

    async with asyncio.timeout(5):
        await assert_refused(runtime.reset_assistant(), 504, "did not start in time")

    assert runtime.assistant_session_id == "assistant"
    live = stored(runtime, "assistant")
    assert (live.source, live.status) == (SessionSource.ASSISTANT, SessionStatus.IDLE)
    # The half-started thread is stopped and gone from the session list.
    assert stopped == launched
    assert [session.id for session in runtime.storage.list_sessions()] == ["assistant"]


async def test_a_reset_whose_launch_fails_leaves_no_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = assistant_runtime(tmp_path, monkeypatch)
    stopped: list[str] = []

    async def create(
        _runtime: SessionRuntime, _request: Any, *, session_id: str, **_kwargs: Any
    ) -> SessionRecord:
        add_session(runtime, session_id, status=SessionStatus.ERROR)
        raise HTTPException(status_code=400, detail="claude: command not found")

    async def stop(_runtime: SessionRuntime, session: SessionRecord) -> None:
        stopped.append(session.id)

    stub_launch(monkeypatch, "codex_app_server", create)
    monkeypatch.setattr(
        get_registry().for_transport("codex_app_server"), "terminate_session", stop
    )

    await assert_refused(runtime.reset_assistant(), 400, "command not found")

    assert len(stopped) == 1
    assert [session.id for session in runtime.storage.list_sessions()] == ["assistant"]
    assert stored(runtime, "assistant").source == SessionSource.ASSISTANT


async def test_a_failed_teardown_keeps_the_launch_s_own_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = assistant_runtime(tmp_path, monkeypatch)

    async def create(*_args: Any, **_kwargs: Any) -> SessionRecord:
        raise HTTPException(status_code=400, detail="claude: command not found")

    stub_launch(monkeypatch, "codex_app_server", create)
    monkeypatch.setattr(runtime, "_discard_launch", raising_async("cannot stop"))

    await assert_refused(runtime.reset_assistant(), 400, "command not found")


async def test_a_cancelled_launch_does_not_wait_for_its_teardown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shutdown cancels the launch, and has seconds before it is killed."""
    runtime = assistant_runtime(tmp_path, monkeypatch)
    launched, stopping = asyncio.Event(), asyncio.Event()

    async def create(
        _runtime: SessionRuntime, _request: Any, *, session_id: str, **_kwargs: Any
    ) -> SessionRecord:
        add_session(runtime, session_id, status=SessionStatus.STARTING)
        launched.set()
        return await hang()

    async def stop(*_args: Any) -> None:
        stopping.set()
        await hang()

    stub_launch(monkeypatch, "codex_app_server", create)
    monkeypatch.setattr(
        get_registry().for_transport("codex_app_server"), "terminate_session", stop
    )
    reset = asyncio.create_task(runtime.reset_assistant())
    await launched.wait()

    async with asyncio.timeout(5):
        await cancel_and_wait(reset)
        await runtime.restores.stop()

    assert stopping.is_set()


async def test_a_terminate_stops_a_reattach_that_hangs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = assistant_runtime(tmp_path, monkeypatch)
    runtime.storage.update_session("assistant", status=SessionStatus.EXITED)
    stub_restores(monkeypatch, {"assistant": hang})

    reattach = asyncio.create_task(runtime.reattach_assistant())
    await until(lambda: runtime.restores.is_restoring("assistant"))
    async with asyncio.timeout(5):
        summary = await runtime.terminate_assistant()

    assert summary.status == SessionStatus.EXITED
    await assert_refused(reattach, 409, "cancelled")


def hang_stopping(
    runtime: SessionRuntime, monkeypatch: pytest.MonkeyPatch, session_id: str
) -> tuple[asyncio.Event, list[str]]:
    """Make the first stop of ``session_id``'s agent wait for the returned event,
    and list every stop of it. A later one finds the adapter without the session."""
    release = asyncio.Event()
    stops: list[str] = []
    stop = runtime._terminate_agent

    async def terminate_agent(session: SessionRecord) -> None:
        if session.id == session_id:
            stops.append(session.id)
            if len(stops) == 1:
                await release.wait()
        await stop(session)

    monkeypatch.setattr(runtime, "_terminate_agent", terminate_agent)
    return release, stops


async def test_a_reset_whose_old_thread_never_stops_holds_up_no_later_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = assistant_runtime(tmp_path, monkeypatch)
    launches = Launches(runtime, monkeypatch)
    hang_stopping(runtime, monkeypatch, "assistant")

    first = asyncio.create_task(runtime.reset_assistant())
    await launches.finish(1)
    await settle()
    second = asyncio.create_task(runtime.reset_assistant())
    await launches.finish(2)
    async with asyncio.timeout(5):
        await second
        summary = await runtime.terminate_assistant()

    assert (summary.session_id, summary.status) == ("fresh-2", SessionStatus.EXITED)
    assert not first.done()
    await cancel_and_wait(first)


async def test_an_attach_whose_old_thread_never_stops_holds_up_no_later_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = assistant_runtime(tmp_path, monkeypatch)
    imported = asyncio.Event()
    imported.set()
    stub_import(runtime, monkeypatch, imported)
    hang_stopping(runtime, monkeypatch, "assistant")

    attach = asyncio.create_task(
        runtime.attach_assistant(backend="codex", thread_id="t")
    )
    await settle()
    async with asyncio.timeout(5):
        summary = await runtime.terminate_assistant()

    assert (summary.session_id, summary.status) == ("adopted", SessionStatus.EXITED)
    assert not attach.done()
    await cancel_and_wait(attach)


async def test_a_terminate_that_hangs_gives_the_lock_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = assistant_runtime(
        tmp_path, monkeypatch, session_restore_timeout_seconds=0.2
    )
    launches = Launches(runtime, monkeypatch)
    release, stops = hang_stopping(runtime, monkeypatch, "assistant")

    async with asyncio.timeout(5):
        for _ in range(2):
            await assert_refused(runtime.terminate_assistant(), 504, "still stopping")
        # The stop is tracked: no second one starts, and no process beside it.
        assert len(stops) == 1
        await assert_refused(runtime.reattach_assistant(), 409, "still shutting down")
        reset = asyncio.create_task(runtime.reset_assistant())
        await launches.finish(1)
        await reset

    # The stop the terminate began ends after the reset recorded the thread's.
    release.set()
    await settle()
    assert_one_assistant(runtime, "fresh-1", stopped={"assistant"})
    events = runtime.storage.list_events("assistant")
    assert [event.text for event in events] == ["Session terminated"]


async def test_a_stop_that_fails_reaches_the_terminate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = assistant_runtime(tmp_path, monkeypatch)
    monkeypatch.setattr(runtime, "_terminate_agent", raising_async("cannot stop"))

    with pytest.raises(RuntimeError, match="cannot stop"):
        await runtime.terminate_assistant()

    assert stored(runtime, "assistant").status == SessionStatus.IDLE


async def test_a_stop_that_fails_after_its_terminate_gave_up_is_logged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    runtime = assistant_runtime(
        tmp_path, monkeypatch, session_restore_timeout_seconds=0.1
    )
    release = asyncio.Event()

    async def fail_late(_: SessionRecord) -> None:
        await release.wait()
        raise RuntimeError("cannot stop")

    monkeypatch.setattr(runtime, "_terminate_agent", fail_late)

    await assert_refused(runtime.terminate_assistant(), 504, "still stopping")
    release.set()
    await settle()

    assert "stopping session assistant failed" in caplog.text
    assert "cannot stop" in caplog.text


def held_stops(monkeypatch: pytest.MonkeyPatch) -> list[asyncio.Event]:
    """Make each stop of a codex agent wait for its own event, listed in the
    order the stops begin."""
    stops: list[asyncio.Event] = []

    async def terminate_session(*_: object) -> None:
        stops.append(asyncio.Event())
        await stops[-1].wait()

    monkeypatch.setattr(
        get_registry().for_transport("codex_app_server"),
        "terminate_session",
        terminate_session,
    )
    return stops


@pytest.mark.parametrize("ends_in_time", [True, False])
async def test_a_terminate_sees_a_reconnect_s_hung_stop_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ends_in_time: bool
) -> None:
    runtime = assistant_runtime(
        tmp_path, monkeypatch, session_restore_timeout_seconds=0.5
    )
    stops = held_stops(monkeypatch)
    await assert_refused(runtime.reattach_assistant(), 504, "timed out")

    terminate = asyncio.create_task(runtime.terminate_assistant())
    if not ends_in_time:
        await assert_refused(terminate, 504, "still stopping")
    await settle()
    # No second stop starts beside the one still going.
    assert len(stops) == 1

    stops[0].set()
    await until(lambda: len(stops) == 2)
    if not ends_in_time:
        # The process counts as stopping until its end is recorded.
        await assert_refused(runtime.reattach_assistant(), 409, "still shutting down")
    stops[1].set()

    if ends_in_time:
        assert (await terminate).status == SessionStatus.EXITED
    await until(lambda: stored(runtime, "assistant").status == SessionStatus.EXITED)


@pytest.mark.parametrize("delete_ends_first", [True, False])
async def test_an_attach_of_a_thread_deleted_meanwhile_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delete_ends_first: bool
) -> None:
    runtime = assistant_runtime(tmp_path, monkeypatch)
    launches = Launches(runtime, monkeypatch)
    imported = asyncio.Event()
    imported.set()
    stub_import(runtime, monkeypatch, imported)
    release, _ = hang_stopping(runtime, monkeypatch, "adopted")
    if delete_ends_first:
        release.set()

    reset = asyncio.create_task(runtime.reset_assistant())
    await settle()
    attach = asyncio.create_task(
        runtime.attach_assistant(backend="codex", thread_id="t")
    )
    await settle()
    delete = asyncio.create_task(runtime.delete("adopted"))
    await settle()
    await launches.finish(1)
    async with asyncio.timeout(5):
        await reset
        await assert_refused(attach, 409, "deleted while it was being attached")
        release.set()
        await delete

    assert_one_assistant(runtime, "fresh-1", stopped={"assistant"})


def restoring_pane_assistant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[SessionRuntime, asyncio.Event]:
    """A runtime whose assistant is a pane thread, restoring until the event is
    set, so that the setup of a started runtime waits for it."""
    runtime = make_runtime(tmp_path, **assistant_settings())
    add_assistant(runtime, transport="tmux")
    release = asyncio.Event()
    stub_restores(monkeypatch, {"assistant": gated_restore(release, noop)})
    monkeypatch.setattr(get_registry().for_transport("tmux"), "terminate_session", noop)
    return runtime, release


async def setup_over(runtime: SessionRuntime) -> None:
    task = runtime.assistant_boot._task
    assert task is not None
    await until(task.done)


async def test_a_terminate_stops_the_setup_a_failed_reset_restarted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, release = restoring_pane_assistant(tmp_path, monkeypatch)
    launches = Launches(runtime, monkeypatch)

    async with started(runtime):
        reset = asyncio.create_task(runtime.reset_assistant())
        await until(lambda: len(launches.gates) == 1)
        terminate = asyncio.create_task(runtime.terminate_assistant())
        await settle()
        await launches.finish(1, succeeds=False)
        with pytest.raises(RuntimeError):
            await reset
        await terminate
        release.set()
        await setup_over(runtime)

        assert_one_assistant(runtime, "assistant", stopped=set())
        assert stored(runtime, "assistant").status == SessionStatus.EXITED


async def test_an_attach_stops_the_setup_a_failed_reset_restarted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, release = restoring_pane_assistant(tmp_path, monkeypatch)
    launches = Launches(runtime, monkeypatch)
    imported = asyncio.Event()
    stub_import(runtime, monkeypatch, imported)

    async with started(runtime):
        reset = asyncio.create_task(runtime.reset_assistant())
        await until(lambda: len(launches.gates) == 1)
        attach = asyncio.create_task(
            runtime.attach_assistant(backend="codex", thread_id="t")
        )
        await settle()
        await launches.finish(1, succeeds=False)
        with pytest.raises(RuntimeError):
            await reset
        imported.set()
        await attach
        release.set()
        await setup_over(runtime)

        assert_one_assistant(runtime, "adopted", stopped={"assistant"})


async def test_a_refused_attach_leaves_the_setup_to_finish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, release = restoring_pane_assistant(tmp_path, monkeypatch)
    launches = Launches(runtime, monkeypatch)
    imported = asyncio.Event()
    imported.set()
    stub_import(runtime, monkeypatch, imported)

    async with started(runtime):
        reset = asyncio.create_task(runtime.reset_assistant())
        await until(lambda: len(launches.gates) == 1)
        attach = asyncio.create_task(
            runtime.attach_assistant(backend="codex", thread_id="t")
        )
        await settle()
        await runtime.delete("adopted")
        await launches.finish(1, succeeds=False)
        with pytest.raises(RuntimeError):
            await reset
        await assert_refused(attach, 409, "deleted while it was being attached")

        task = runtime.assistant_boot._task
        assert task is not None and not task.done()
        release.set()
        await setup_over(runtime)


async def test_a_terminate_ends_the_thread_though_the_stop_before_it_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = assistant_runtime(
        tmp_path, monkeypatch, session_restore_timeout_seconds=0.5
    )
    release = asyncio.Event()
    stops: list[None] = []

    async def terminate_session(*_: object) -> None:
        stops.append(None)
        if len(stops) == 1:
            await release.wait()
            raise RuntimeError("cannot stop")

    monkeypatch.setattr(
        get_registry().for_transport("codex_app_server"),
        "terminate_session",
        terminate_session,
    )
    await assert_refused(runtime.reattach_assistant(), 504, "timed out")

    terminate = asyncio.create_task(runtime.terminate_assistant())
    await settle()
    release.set()

    assert (await terminate).status == SessionStatus.EXITED
