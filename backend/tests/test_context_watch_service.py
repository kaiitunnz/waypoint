"""The context watch service on a real storage and runtime, with message delivery
and timers faked. Nothing sleeps: ``World.idle`` lets the consumer and the effect
tasks finish, and ``World.fire`` runs the next timer."""

import asyncio
import threading
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from session_deletion import delete_session
from waypoint.context_watch import machine
from waypoint.context_watch.contracts import (
    ALERT_RETRY_SEC,
    PAIR_RECENT_SEC,
    REMINDER_SEC,
    Pair,
    WatchRecord,
)
from waypoint.context_watch.service import ContextWatchService
from waypoint.runtime import SessionRuntime
from waypoint.schemas import (
    ContextWatchGrounding,
    ContextWatchLevel,
    ContextWatchParkLevel,
    ContextWatchPhase,
    EventKind,
    EventRecord,
    HeldMessageRecord,
    SessionContextUsage,
    SessionRecord,
    SessionSource,
    SessionStatus,
)
from waypoint.settings import Settings
from waypoint.storage import Storage

T, L = "target-1", "lead-1"
PROCEED, PARK = ContextWatchGrounding.PROCEED, ContextWatchGrounding.PARK
G = "Ground yourself comprehensively and proceed"
NORMAL, PARKING, COMPACTING, USER_HELD = (
    ContextWatchPhase.NORMAL,
    ContextWatchPhase.PARKING,
    ContextWatchPhase.COMPACTING,
    ContextWatchPhase.USER_HELD,
)
ARMED, FIRST, SECOND = (
    ContextWatchLevel.ARMED,
    ContextWatchLevel.FIRST,
    ContextWatchLevel.SECOND,
)


class Timers:
    """Stands in for ``loop.call_later``: timers fire when the test says so."""

    def __init__(self, world: "World") -> None:
        self.world = world
        self.pending: list[tuple[float, Callable[..., None], tuple[Any, ...], Any]] = []

    def call_later(
        self, delay: float, callback: Callable[..., None], *args: Any
    ) -> Any:
        handle = MagicMock()
        handle.cancelled.return_value = False
        handle.cancel.side_effect = lambda: handle.cancelled.configure_mock(
            return_value=True
        )
        self.pending.append((self.world.t + delay, callback, args, handle))
        return handle

    def due(self) -> list[float]:
        return sorted(at for at, _, _, h in self.pending if not h.cancelled())


class Deliver:
    """Stands in for ``held.deliver``."""

    def __init__(self, world: "World") -> None:
        self.world = world
        self.calls: list[tuple[str, str, str | None, Any]] = []
        self.results: list[Any] = []
        self.gate: asyncio.Event | None = None
        self.on_send: Callable[[str, str], None] | None = None

    async def __call__(self, session_id: str, request: Any, origin: Any) -> Any:
        self.calls.append((session_id, request.text, request.sender_session_id, origin))
        if self.on_send is not None:
            self.on_send(session_id, request.text)
        if self.gate is not None:
            await self.gate.wait()
        result = self.results.pop(0) if self.results else "delivered"
        if isinstance(result, Exception):
            raise result
        if result == "held":
            return MagicMock(spec=HeldMessageRecord)
        if result == "hang":
            await asyncio.sleep(3600)
        return self.world.runtime.get_session(session_id)

    def texts(self, to: str | None = None) -> list[str]:
        return [text for sid, text, _, _ in self.calls if to is None or sid == to]

    def levels(self) -> list[str]:
        return [
            text.split("level=")[1].split("]")[0].split(" ")[0]
            for sid, text, *_ in self.calls
            if sid == L and "level=" in text
        ]


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.t = time.time()
        self.settings = Settings(data_dir=tmp_path / "data")
        self.settings.ensure_dirs()
        self.runtime = SessionRuntime(
            self.settings, Storage(self.settings.database_path)
        )
        self.published: list[str] = []
        self.timers = Timers(self)
        self.deliver = Deliver(self)
        self._wire()

    def _wire(self) -> None:
        self.service: ContextWatchService = self.runtime.context_watch
        self.service._clock = lambda: self.t
        self.service._call_later = self.timers.call_later
        self.runtime.held.deliver = self.deliver  # type: ignore[method-assign]
        self.runtime.publish_session_state_only = self.published.append  # type: ignore[assignment]

    async def boot(self) -> None:
        await self.service.start()

    async def reopen(self) -> None:
        """A new process on the same database."""
        await self.service.stop()
        self.runtime = SessionRuntime(
            self.settings, Storage(self.settings.database_path)
        )
        self.published = []
        self.timers = Timers(self)
        self.deliver = Deliver(self)
        self._wire()
        await self.boot()

    def session(
        self,
        sid: str,
        backend: str = "codex",
        transport: str = "codex_app_server",
        status: SessionStatus = SessionStatus.IDLE,
    ) -> None:
        now = datetime.fromtimestamp(self.t, UTC)
        quiet = datetime.fromtimestamp(self.t - 1000, UTC)
        directory = self.settings.sessions_dir / sid
        directory.mkdir(parents=True, exist_ok=True)
        self.runtime.storage.create_session(
            SessionRecord(
                id=sid,
                backend=backend,
                source=SessionSource.MANAGED,
                transport=transport,
                title=sid,
                cwd="/tmp",
                status=status,
                created_at=now,
                updated_at=now,
                last_event_at=quiet,
                raw_log_path=str(directory / "raw.log"),
                structured_log_path=str(directory / "events.jsonl"),
            )
        )

    def usage(self, sid: str, pct: float, at: float | None = None) -> None:
        self.runtime.storage.update_session(
            sid,
            context_usage=SessionContextUsage(
                used_tokens=int(pct * 1000) * 1000,
                context_window_tokens=1_000_000,
                updated_at=datetime.fromtimestamp(self.t if at is None else at, UTC),
                source="codex",
            ),
        )

    def status(self, sid: str, status: SessionStatus) -> None:
        self.runtime.storage.update_session(sid, status=status)

    def quiet_since(self, sid: str, seconds: float) -> None:
        self.runtime.storage.connection.execute(
            "UPDATE sessions SET last_event_at = ? WHERE id = ?",
            (datetime.fromtimestamp(self.t - seconds, UTC).isoformat(), sid),
        )
        self.runtime.storage.connection.commit()

    def hang_the_next_send(self) -> None:
        """The next delivery never answers, and a send gives up on it quickly."""
        self.deliver.results = ["hang"]
        self.service._send_timeout = 0.2

    async def idle(self) -> None:
        svc = self.service
        for _ in range(100):
            await asyncio.sleep(0)
            if (
                not svc._index._pending
                and not svc._index._wake.is_set()
                and all(t.done() for t in svc._tasks)
            ):
                await asyncio.sleep(0)
                if not svc._index._pending and all(t.done() for t in svc._tasks):
                    return
        raise AssertionError("the service never went idle")

    async def settle(self) -> None:
        """Let queued callbacks and ready tasks run, ignoring a send that hangs."""
        for _ in range(30):
            await asyncio.sleep(0)

    async def fire(self) -> float:
        """Run the earliest live timer; return the time it fired at."""
        live = [p for p in self.timers.pending if not p[3].cancelled()]
        assert live, "no timer is armed"
        live.sort(key=lambda p: p[0])
        at, callback, args, handle = live[0]
        self.timers.pending.remove(live[0])
        self.t = max(self.t, at)
        callback(*args)
        await self.idle()
        return at

    def watch(self, sid: str = T) -> WatchRecord:
        record = self.runtime.storage.context_watches.get(sid)
        assert record is not None
        return record

    async def start_watch(self, **kw: Any) -> None:
        await self.service.start_watch(T, kw.pop("lead_id", L), **kw)
        await self.idle()
        self.deliver.calls.clear()


def spy_evaluations(world: World) -> list[str]:
    """Record every evaluation the consumer runs."""
    evaluations: list[str] = []
    real = world.service._evaluate

    def evaluate(sid: str) -> None:
        evaluations.append(sid)
        real(sid)

    world.service._evaluate = evaluate  # type: ignore[method-assign]
    return evaluations


@pytest.fixture
async def world(tmp_path: Path) -> Any:
    w = World(tmp_path)
    w.session(T)
    w.session(L)
    await w.boot()
    yield w
    await w.service.stop()


# ---- starting, status, errors -----------------------------------------------------------


async def test_a_started_watch_shows_on_the_session_and_publishes_once(
    world: World,
) -> None:
    await world.start_watch(handoff="notes.md", prompts={"alert": "{pct}"})
    session = world.runtime.get_session(T)
    assert session.context_watch is not None
    assert (session.context_watch.lead_id, session.context_watch.handoff) == (
        L,
        "notes.md",
    )
    assert session.context_watch.overrides == ["alert"]
    assert world.published == [T]
    status = world.service.get_watch(T)
    assert status.config.first == 0.6 and status.config.second == 0.7
    assert [p.name for p in status.prompts if p.overridden] == ["alert"]
    assert [w.target_id for w in world.service.list_watches(L)] == [T]
    assert world.service.list_watches("nobody") == []


@pytest.mark.parametrize(
    ("kw", "code"),
    [
        ({"lead_id": "ghost"}, 404),
        ({"first": 0.8, "second": 0.7}, 422),
        ({"first": 0.0}, 422),
        ({"prompts": {"alert": "{nope}"}}, 422),
        ({"prompts": {"nope": "x"}}, 422),
    ],
)
async def test_a_watch_that_cannot_start_says_why(
    world: World, kw: dict[str, Any], code: int
) -> None:
    with pytest.raises(HTTPException) as err:
        await world.service.start_watch(T, **{"lead_id": L, **kw})
    assert err.value.status_code == code
    assert world.runtime.storage.context_watches.get(T) is None


async def test_a_second_watch_and_an_unknown_target_are_refused(world: World) -> None:
    await world.start_watch()
    with pytest.raises(HTTPException) as err:
        await world.service.start_watch(T, L)
    assert err.value.status_code == 409
    with pytest.raises(HTTPException) as err:
        await world.service.start_watch("ghost", L)
    assert err.value.status_code == 404
    with pytest.raises(HTTPException) as err:
        world.service.get_watch("ghost")
    assert err.value.status_code == 404


# ---- alerts ---------------------------------------------------------------------------------


async def test_the_first_and_second_alerts_reach_the_lead_once_each(
    world: World,
) -> None:
    await world.start_watch()
    world.published.clear()
    world.usage(T, 0.65)
    await world.idle()
    assert world.deliver.levels() == ["first"]
    to, text, sender, origin = world.deliver.calls[0]
    assert (to, sender, origin.value) == (L, T, "agent")
    assert text.startswith(f'[ctx-watch target={T} "{T}" cycle=1 level=first]')
    assert world.runtime.get_session(T).context_watch.level is FIRST  # type: ignore[union-attr]
    assert world.published == [T]
    world.usage(T, 0.66)
    await world.idle()
    assert world.deliver.levels() == ["first"], "one alert per level"
    world.usage(T, 0.75)
    await world.idle()
    assert world.deliver.levels() == ["first", "second"]
    assert world.watch().state.cycle is SECOND


async def test_a_reminder_comes_from_a_timer_that_exists_only_while_due(
    world: World,
) -> None:
    await world.start_watch()
    assert world.timers.due() == [], "a watch below its threshold holds no timer"
    world.usage(T, 0.65)
    await world.idle()
    assert world.timers.due() == [world.t + REMINDER_SEC]
    await world.fire()
    assert world.deliver.levels() == ["first", "reminder-first"]


async def test_an_overridden_alert_text_is_the_one_sent(world: World) -> None:
    await world.start_watch(prompts={"alert": "{title} at {pct}"})
    world.usage(T, 0.65)
    await world.idle()
    assert (
        world.deliver.calls[0][1]
        == f'[ctx-watch target={T} "{T}" cycle=1 level=first] {T} at 65%'
    )


async def test_a_refused_alert_is_retried_by_a_timer(world: World) -> None:
    await world.start_watch()
    world.deliver.results = [HTTPException(409, "busy")]
    world.usage(T, 0.65)
    await world.idle()
    assert world.watch().state.cycle is ARMED
    assert world.timers.due() == [world.t + ALERT_RETRY_SEC]
    await world.fire()
    assert world.deliver.levels() == ["first", "first"]
    assert world.watch().state.cycle is FIRST


async def test_an_alert_that_gets_no_answer_counts_as_sent_and_is_not_resent(
    world: World,
) -> None:
    await world.start_watch()
    world.hang_the_next_send()
    world.usage(T, 0.65)
    await asyncio.sleep(0.4)
    await world.settle()
    assert world.deliver.levels() == ["first"]
    assert world.watch().state.cycle is FIRST
    assert "send: unknown" in world.watch().state.log[-1]


async def test_a_gone_lead_holds_alerts_and_a_returning_lead_gets_them(
    world: World,
) -> None:
    await world.start_watch()
    world.status(L, SessionStatus.EXITED)
    await world.idle()
    summary = world.runtime.get_session(T).context_watch
    assert summary is not None and summary.lead_gone
    world.usage(T, 0.9)
    await world.idle()
    assert world.deliver.calls == []
    world.status(L, SessionStatus.IDLE)
    await world.idle()
    assert world.deliver.levels() == ["second"]
    assert not world.runtime.get_session(T).context_watch.lead_gone  # type: ignore[union-attr]


async def test_a_deleted_lead_is_gone_and_set_lead_repoints(world: World) -> None:
    world.session("lead-2")
    await world.start_watch()
    delete_session(world.runtime.storage, L)
    await world.idle()
    assert world.runtime.get_session(T).context_watch.lead_gone  # type: ignore[union-attr]
    status = await world.service.update_watch(T, lead_id="lead-2")
    await world.idle()
    assert status.config.lead_id == "lead-2" and not status.lead_gone
    world.usage(T, 0.65)
    await world.idle()
    assert [sid for sid, *_ in world.deliver.calls] == ["lead-2"]


# ---- what costs nothing ----------------------------------------------------------------------


async def test_an_unwatched_session_never_reaches_the_consumer(world: World) -> None:
    world.session("other")
    await world.start_watch()
    evaluations = spy_evaluations(world)
    for pct in (0.5, 0.9, 0.2):
        world.usage("other", pct)
    world.status("other", SessionStatus.RUNNING)
    await world.idle()
    assert evaluations == [] and world.service._index._queued == set()


async def test_usage_far_below_the_threshold_is_dropped_in_the_listener(
    world: World,
) -> None:
    await world.start_watch()
    evaluations = spy_evaluations(world)
    for pct in (0.1, 0.3, 0.59):
        world.usage(T, pct)
    await world.idle()
    assert evaluations == []
    world.usage(T, 0.61)
    await world.idle()
    assert evaluations[0] == T and world.deliver.levels() == ["first"]


async def test_a_write_that_sets_focus_and_usage_together_reads_the_usage(
    world: World,
) -> None:
    await world.start_watch()
    evaluations = spy_evaluations(world)
    world.runtime.storage.update_session(
        T,
        focus=True,
        context_usage=SessionContextUsage(
            used_tokens=650_000,
            context_window_tokens=1_000_000,
            updated_at=datetime.fromtimestamp(world.t, UTC),
            source="codex",
        ),
    )
    await world.idle()
    assert evaluations and world.deliver.levels() == ["first"]


class Untouched(Mapping[str, Any]):
    """A metadata mapping that fails on any read."""

    def __getitem__(self, key: str) -> Any:
        raise AssertionError(f"read {key!r}")

    def __iter__(self) -> Iterator[str]:
        raise AssertionError("iterated")

    def __len__(self) -> int:
        raise AssertionError("measured")


async def test_a_status_event_of_an_unwatched_session_is_dropped_at_the_lookup(
    world: World,
) -> None:
    world.service._index.on_event("nobody", Untouched())
    world.service._index.on_write("nobody", Untouched())
    assert world.service._index._queued == set()


async def test_an_event_that_awaits_an_answer_wakes_a_watch_that_has_alerted(
    world: World,
) -> None:
    await world.start_watch()
    world.usage(T, 0.65)
    await world.idle()
    evaluations = spy_evaluations(world)
    world.service._index.on_event(T, {"status": "idle"})
    assert world.service._index._queued == set()
    world.service._index.on_event(T, {"status": "idle", "awaiting_answer": True})
    assert world.service._index._queued == {T}
    await world.idle()
    assert evaluations == [T]


async def test_what_an_idle_armed_watch_does_between_turns_costs_nothing(
    world: World,
) -> None:
    await world.start_watch()
    evaluations = spy_evaluations(world)
    for status in (
        SessionStatus.RUNNING,
        SessionStatus.IDLE,
        SessionStatus.WAITING_INPUT,
    ):
        world.status(T, status)
    world.runtime.set_focus(T, True)
    await world.idle()
    assert evaluations == []


async def test_a_repeated_status_is_dropped_and_a_burst_is_one_evaluation(
    world: World,
) -> None:
    await world.start_watch()
    world.usage(T, 0.65)
    await world.idle()
    evaluations = spy_evaluations(world)
    world.status(T, SessionStatus.RUNNING)
    await world.idle()
    assert evaluations == [T]
    for _ in range(5):
        world.status(T, SessionStatus.RUNNING)
    await world.idle()
    assert evaluations == [T], "the same status again is not an edge"
    for _ in range(10):
        world.status(T, SessionStatus.IDLE)
        world.status(T, SessionStatus.RUNNING)
    await world.idle()
    assert evaluations == [T, T], "ten edges in one tick evaluate once"


async def test_a_write_from_a_worker_thread_reaches_the_consumer(world: World) -> None:
    await world.start_watch()
    await asyncio.to_thread(world.usage, T, 0.65)
    await world.idle()
    assert world.deliver.levels() == ["first"]


async def test_no_edge_is_lost_between_the_consumers_read_and_the_next_write(
    world: World,
) -> None:
    """A pair waits for the target to go idle; the status flips running → idle on a
    worker thread right after the consumer read ``running``."""
    await world.start_watch()
    world.quiet_since(T, 1000)
    await world.service.compact(T, PROCEED)
    world.deliver.calls.clear()
    world.status(T, SessionStatus.RUNNING)
    await world.idle()
    assert world.deliver.calls == []
    real = world.service._observe
    flipped = threading.Event()

    def observe(live: Any) -> Any:
        obs = real(live)
        if not flipped.is_set():
            flipped.set()
            thread = threading.Thread(
                target=lambda: world.status(T, SessionStatus.IDLE)
            )
            thread.start()
            thread.join()
        return obs

    world.service._observe = observe  # type: ignore[method-assign]
    world.status(T, SessionStatus.IDLE)
    world.status(T, SessionStatus.RUNNING)
    await world.idle()
    world.service._observe = real  # type: ignore[method-assign]
    await world.idle()
    world.quiet_since(T, 1000)
    world.status(T, SessionStatus.IDLE)
    await world.idle()
    assert "/compact" in world.deliver.texts(T)


# ---- restart ----------------------------------------------------------------------------------


async def test_a_watch_survives_a_restart_and_alerts_again(world: World) -> None:
    await world.start_watch()
    world.usage(T, 0.65)
    await world.idle()
    assert world.deliver.levels() == ["first"]
    await world.reopen()
    assert world.runtime.get_session(T).context_watch is not None
    assert world.deliver.calls == [], "nothing is resent for a recorded alert"
    world.usage(T, 0.75)
    await world.idle()
    assert world.deliver.levels() == ["second"]


async def test_a_threshold_crossed_while_the_backend_was_down_alerts_at_boot(
    world: World,
) -> None:
    await world.start_watch()
    await world.service.stop()
    world.usage(T, 0.9)
    await world.reopen()
    await world.idle()
    assert world.deliver.levels() == ["second"]


async def test_a_pair_in_flight_resumes_after_a_restart(world: World) -> None:
    await world.start_watch()
    world.status(T, SessionStatus.RUNNING)
    await world.idle()
    await world.service.compact(T, PROCEED)
    assert world.watch().state.pair is not None
    await world.reopen()
    assert world.deliver.texts(T) == [], "a busy target is still waited for"
    world.quiet_since(T, 1000)
    world.status(T, SessionStatus.IDLE)
    await world.idle()
    assert world.deliver.texts(T)[0] == "/compact"


async def test_a_send_a_restart_interrupted_is_reported_not_resent(
    world: World,
) -> None:
    await world.start_watch()
    record = world.watch()
    record.state.pair = Pair(
        grounding=PROCEED,
        command="/compact",
        step="compact",
        deadline_at=world.t + 600,
        sending=True,
    )
    machine.write_phase(record, PARKING, world.t, PROCEED)
    world.runtime.storage.context_watches.save(record)
    await world.reopen()
    await world.idle()
    assert world.deliver.levels() == ["pair-failed"]
    assert "restarted while sending /compact" in world.deliver.calls[0][1]
    assert "/compact" not in world.deliver.texts(T)
    assert world.watch().state.pair is None


async def test_a_restoring_target_is_not_sent_to(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await world.start_watch()
    restoring = [True]
    monkeypatch.setattr(
        world.runtime.restores, "holds_sends", lambda sid: restoring[0] and sid == T
    )
    await world.service.compact(T, PROCEED)
    await world.idle()
    assert world.deliver.texts(T) == []
    assert world.timers.due()
    restoring[0] = False
    await world.fire()
    assert world.deliver.texts(T)[0] == "/compact"


# ---- commands -----------------------------------------------------------------------------------


async def test_stopping_a_watch_during_a_send_does_not_resurrect_it(
    world: World,
) -> None:
    await world.start_watch()
    world.deliver.gate = asyncio.Event()
    world.deliver.on_send = None
    world.usage(T, 0.65)
    await asyncio.sleep(0.01)
    await world.service.stop_watch(T)
    world.deliver.gate.set()
    await world.idle()
    assert world.runtime.storage.context_watches.get(T) is None
    assert world.runtime.get_session(T).context_watch is None
    assert T not in world.service._index.live
    assert world.service._index._roles.get(T) is None


async def test_deleting_the_target_drops_its_watch(world: World) -> None:
    await world.start_watch()
    delete_session(world.runtime.storage, T)
    await world.idle()
    assert T not in world.service._index.live
    assert world.runtime.storage.context_watches.load_all() == []
    assert world.service._index._roles.get(T) is None


async def test_stopping_the_service_unregisters_the_listener(world: World) -> None:
    await world.start_watch()
    assert world.service._index in world.runtime.storage._session_write_listeners
    await world.service.stop()
    assert world.service._index not in world.runtime.storage._session_write_listeners
    world.usage(T, 0.9)
    assert world.service._index._queued == set()


async def test_phase_and_config_commands_take_effect_without_a_new_write(
    world: World,
) -> None:
    await world.start_watch()
    world.usage(T, 0.65)
    await world.idle()
    await world.service.set_phase(T, USER_HELD)
    assert world.runtime.get_session(T).context_watch.phase is USER_HELD  # type: ignore[union-attr]
    world.usage(T, 0.75)
    await world.idle()
    assert world.deliver.levels() == ["first"], "held silences the second alert"
    await world.service.set_phase(T, NORMAL)
    await world.idle()
    assert world.deliver.levels() == ["first", "second"]
    status = await world.service.update_watch(T, first=0.2, second=0.3)
    assert (status.config.first, status.config.second) == (0.2, 0.3)
    with pytest.raises(HTTPException) as err:
        await world.service.update_watch(T, first=0.9)
    assert err.value.status_code == 422


async def test_prompts_are_merged_and_cleared(world: World) -> None:
    await world.start_watch(prompts={"alert": "a {pct}", "grounding": "go {action}"})
    status = await world.service.update_watch(
        T, prompts={"alert": None, "park_first": "park {notes}"}
    )
    assert sorted(status.config.prompts) == ["grounding", "park_first"]
    with pytest.raises(HTTPException):
        await world.service.update_watch(T, prompts={"alert": "{bad}"})
    status = await world.service.update_watch(T, handoff="n.md", handoff_set=True)
    assert status.config.handoff == "n.md"
    status = await world.service.update_watch(T, handoff=None, handoff_set=True)
    assert status.config.handoff is None


async def test_an_exited_target_lapses_its_phase_and_keeps_its_watch(
    world: World,
) -> None:
    await world.start_watch()
    await world.service.set_phase(T, PARKING, PROCEED)
    world.status(T, SessionStatus.EXITED)
    await world.idle()
    assert world.runtime.get_session(T).context_watch.phase is NORMAL  # type: ignore[union-attr]
    assert world.timers.due() == []
    world.status(T, SessionStatus.IDLE)
    await world.idle()
    assert world.runtime.get_session(T).context_watch is not None


# ---- compaction ------------------------------------------------------------------------------------


async def test_a_deferred_compaction_sends_compact_then_the_grounding(
    world: World,
) -> None:
    await world.start_watch()
    world.quiet_since(T, 1000)

    def on_send(sid: str, text: str) -> None:
        if sid == T and text == "/compact":
            world.runtime.storage.connection.execute(
                "UPDATE sessions SET last_event_at = ? WHERE id = ?",
                (datetime.fromtimestamp(world.t, UTC).isoformat(), T),
            )

    world.deliver.on_send = on_send
    result = await world.service.compact(T, PROCEED)
    assert "follows once it is idle" in result.message
    await world.idle()
    assert world.deliver.texts(T) == ["/compact"]
    assert world.deliver.calls[0][2] == L
    await world.fire()
    assert world.deliver.texts(T) == ["/compact", G]
    assert world.watch().state.pair is None
    assert world.runtime.get_session(T).context_watch.phase is COMPACTING  # type: ignore[union-attr]


async def test_a_busy_target_is_waited_for(world: World) -> None:
    await world.start_watch()
    world.status(T, SessionStatus.RUNNING)
    await world.idle()
    await world.service.compact(T, PROCEED)
    await world.idle()
    assert world.deliver.texts(T) == []
    world.status(T, SessionStatus.IDLE)
    await world.idle()
    assert world.deliver.texts(T)[:1] == ["/compact"]


async def test_compact_refuses_a_session_it_cannot_compact_and_one_that_needs_a_person(
    world: World,
) -> None:
    await world.start_watch()
    world.session("tmux-one", backend="codex", transport="tmux")
    await world.service.start_watch("tmux-one", L)
    with pytest.raises(HTTPException) as err:
        await world.service.compact("tmux-one", PROCEED)
    assert err.value.status_code == 409 and "cannot be compacted" in err.value.detail
    world.status(T, SessionStatus.ERROR)
    with pytest.raises(HTTPException) as err:
        await world.service.compact(T, PROCEED)
    assert "error and needs a person first" in err.value.detail
    world.status(T, SessionStatus.IDLE)
    await world.service.compact(T, PROCEED)
    with pytest.raises(HTTPException) as err:
        await world.service.compact(T, PROCEED)
    assert "already running" in err.value.detail


async def test_two_compacts_at_once_start_one_pair(world: World) -> None:
    await world.start_watch()
    world.session("claude-1", backend="claude_code", transport="claude_cli")
    await world.service.start_watch("claude-1", L)
    world.deliver.gate = asyncio.Event()
    first = asyncio.ensure_future(world.service.compact("claude-1", PROCEED))
    await asyncio.sleep(0.01)
    with pytest.raises(HTTPException) as err:
        await world.service.compact("claude-1", PROCEED)
    assert "command on claude-1 is still running" in err.value.detail
    world.deliver.gate.set()
    await first
    assert world.deliver.texts("claude-1") == ["/compact", G]


def claude(world: World, status: SessionStatus = SessionStatus.IDLE) -> str:
    world.session(
        "claude-1", backend="claude_code", transport="claude_cli", status=status
    )
    return "claude-1"


async def test_an_idle_claude_target_gets_both_at_once(world: World) -> None:
    sid = claude(world)
    await world.service.start_watch(sid, L)
    result = await world.service.compact(sid, PROCEED)
    assert world.deliver.texts(sid) == ["/compact", G]
    assert (result.compact, result.grounding) == ("delivered", "delivered")
    assert world.watch(sid).state.pair is None
    assert world.watch(sid).effective_phase().phase is COMPACTING


async def test_a_running_claude_target_gets_compact_now_and_the_grounding_after(
    world: World,
) -> None:
    sid = claude(world, SessionStatus.RUNNING)
    await world.service.start_watch(sid, L)
    result = await world.service.compact(sid, PROCEED)
    assert world.deliver.texts(sid) == ["/compact"]
    assert "once the turn has ended" in result.message
    assert world.watch(sid).state.pair is not None
    assert world.watch(sid).state.phase.grounding_pending
    world.status(sid, SessionStatus.IDLE)
    await world.idle()
    assert world.deliver.texts(sid) == ["/compact", G]
    assert world.watch(sid).state.pair is None


async def test_a_claude_self_compact_sends_compact_in_its_own_turn(
    world: World,
) -> None:
    sid = claude(world, SessionStatus.RUNNING)
    await world.service.start_watch(sid, sid)
    await world.service.compact(sid, PROCEED, own_turn=True)
    assert world.deliver.texts(sid) == ["/compact"]
    world.status(sid, SessionStatus.IDLE)
    await world.idle()
    assert world.deliver.texts(sid) == ["/compact", G]


async def test_an_unconfirmed_compact_fails_the_command_and_changes_nothing(
    world: World,
) -> None:
    sid = claude(world)
    await world.service.start_watch(sid, L)
    world.hang_the_next_send()
    with pytest.raises(HTTPException) as err:
        await world.service.compact(sid, PROCEED)
    assert "not confirmed (send: unknown)" in err.value.detail
    assert world.watch(sid).state.pair is None
    assert world.watch(sid).effective_phase().phase is NORMAL
    world.deliver.results = [HTTPException(409, "no")]
    with pytest.raises(HTTPException) as err:
        await world.service.compact(sid, PROCEED)
    assert "not confirmed (send: refused)" in err.value.detail


async def test_a_held_claude_pair_queues_both_and_alerts(world: World) -> None:
    sid = claude(world)
    await world.service.start_watch(sid, L)
    world.deliver.results = ["held", "held"]
    result = await world.service.compact(sid, PROCEED)
    await world.idle()
    assert (result.compact, result.grounding) == ("held", "held")
    assert world.deliver.levels() == ["pair-held"]
    assert world.deliver.texts(sid) == ["/compact", G]


@pytest.mark.parametrize(
    "results",
    [("held", "delivered"), ("delivered", "held")],
    ids=["compact held", "grounding held"],
)
async def test_either_held_message_of_a_claude_pair_alerts_the_lead(
    world: World, results: tuple[str, str]
) -> None:
    sid = claude(world)
    await world.service.start_watch(sid, L)
    world.deliver.results = list(results)
    await world.service.compact(sid, PROCEED)
    await world.idle()
    assert world.deliver.levels() == ["pair-held"]
    assert world.deliver.texts(sid) == ["/compact", G]


async def test_a_refused_immediate_grounding_falls_back_to_the_turns_end(
    world: World,
) -> None:
    sid = claude(world)
    await world.service.start_watch(sid, L)
    world.deliver.results = ["delivered", HTTPException(409, "busy")]
    result = await world.service.compact(sid, PROCEED)
    assert "once the turn has ended" in result.message
    assert world.watch(sid).state.pair is not None


async def test_grounding_only_on_claude_skips_compact(world: World) -> None:
    sid = claude(world)
    await world.service.start_watch(sid, L)
    await world.service.compact(sid, PARK, grounding_only=True)
    assert world.deliver.texts(sid) == ["Ground yourself comprehensively and park"]


async def test_a_pair_just_sent_refuses_another_until_the_window_passes(
    world: World,
) -> None:
    sid = claude(world)
    await world.service.start_watch(sid, L)
    await world.service.compact(sid, PROCEED)
    world.deliver.calls.clear()
    with pytest.raises(HTTPException) as err:
        await world.service.compact(sid, PROCEED)
    assert "just now; wait 60s" in err.value.detail
    world.t += PAIR_RECENT_SEC
    await world.service.compact(sid, PROCEED)
    assert world.deliver.texts(sid) == ["/compact", G]


async def test_an_overridden_grounding_is_the_one_delivered(world: World) -> None:
    sid = claude(world)
    await world.service.start_watch(
        sid, L, handoff="n.md", prompts={"grounding": "Back to {notes_path}; {action}"}
    )
    await world.service.compact(sid, PARK)
    assert world.deliver.texts(sid)[-1] == "Back to n.md; park"


async def test_the_handoff_names_the_notes_in_the_default_grounding(
    world: World,
) -> None:
    sid = claude(world)
    await world.service.start_watch(sid, L, handoff="docs/n.md")
    await world.service.compact(sid, PROCEED)
    assert world.deliver.texts(sid)[-1] == (
        "Re-read docs/n.md, then ground yourself comprehensively and proceed"
    )


# ---- park --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("level", "grounding", "needle"),
    [
        ("first", PROCEED, "Find a good checkpoint"),
        ("second", PROCEED, "Stop the current work"),
        ("redrive", PARK, "Update your notes and park"),
    ],
)
async def test_park_sends_the_request_and_records_the_matching_phase(
    world: World, level: str, grounding: ContextWatchGrounding, needle: str
) -> None:
    await world.start_watch()
    world.usage(T, 0.65)
    await world.idle()
    world.deliver.calls.clear()
    result = await world.service.park(T, ContextWatchParkLevel(level))
    to, text, sender, _ = world.deliver.calls[0]
    assert (to, sender) == (T, L)
    assert text.startswith(f"[wp-msg from={L} reply-to={L}] ") and needle in text
    assert result.park == "delivered"
    record = world.watch()
    assert record.effective_phase().phase is PARKING
    assert record.effective_phase().grounding is grounding
    if level == "first":
        assert "Your context is at 65%." in text


async def test_an_overridden_park_text_names_the_notes(world: World) -> None:
    await world.start_watch(
        handoff="n.md", prompts={"park_second": "Park now: {notes}"}
    )
    await world.service.park(T, ContextWatchParkLevel.SECOND)
    assert world.deliver.calls[0][1].endswith("] Park now: your notes (n.md)")


async def test_park_refuses_a_stopped_target_or_one_with_a_pair_in_flight(
    world: World,
) -> None:
    await world.start_watch()
    await world.service.set_phase(T, COMPACTING, PROCEED)
    await world.service.park(
        T, ContextWatchParkLevel.SECOND
    )  # the pair finished: refill, park again
    assert world.deliver.calls and world.watch().effective_phase().phase is PARKING
    world.deliver.calls.clear()
    world.status(T, SessionStatus.RUNNING)
    await world.idle()
    await world.service.compact(T, PROCEED)
    with pytest.raises(HTTPException) as err:
        await world.service.park(T, ContextWatchParkLevel.FIRST)
    assert "already running" in err.value.detail
    await world.service.stop_watch(T)
    await world.service.start_watch(T, L)
    world.status(T, SessionStatus.ERROR)
    world.deliver.calls.clear()
    with pytest.raises(HTTPException) as err:
        await world.service.park(T, ContextWatchParkLevel.FIRST)
    assert "needs a person first" in err.value.detail
    assert world.deliver.calls == []


async def test_an_unconfirmed_park_request_is_not_recorded(world: World) -> None:
    await world.start_watch()
    world.hang_the_next_send()
    with pytest.raises(HTTPException) as err:
        await world.service.park(T, ContextWatchParkLevel.FIRST)
    assert "not confirmed" in err.value.detail
    assert world.watch().effective_phase().phase is NORMAL


async def test_force_compacts_an_interrupted_target_and_logs_what_it_overrode(
    world: World,
) -> None:
    sid = claude(world, SessionStatus.INTERRUPTED)
    await world.service.start_watch(sid, L)
    with pytest.raises(HTTPException) as err:
        await world.service.compact(sid, PROCEED)
    assert "needs a person first; force overrides this" in err.value.detail
    assert world.deliver.texts(sid) == []
    result = await world.service.compact(sid, PROCEED, force=True)
    assert world.deliver.texts(sid) == ["/compact", G]
    assert (result.compact, result.grounding) == ("delivered", "delivered")
    assert any(
        "forced past" in line and "interrupted" in line
        for line in world.watch(sid).state.log
    )


async def test_a_forced_deferred_pair_reaches_an_interrupted_target(
    world: World,
) -> None:
    await world.start_watch()
    world.status(T, SessionStatus.INTERRUPTED)
    world.deliver.on_send = lambda sid, text: (
        world.status(sid, SessionStatus.RUNNING) if text == "/compact" else None
    )
    await world.service.compact(T, PROCEED, force=True)
    await world.idle()
    assert world.deliver.texts(T) == ["/compact"]
    world.status(T, SessionStatus.IDLE)
    await world.idle()
    assert world.deliver.texts(T) == ["/compact", G]


async def test_force_replaces_a_compaction_in_flight_but_not_one_mid_send(
    world: World,
) -> None:
    await world.start_watch()
    world.status(T, SessionStatus.RUNNING)
    await world.idle()
    await world.service.compact(T, PROCEED)
    with pytest.raises(HTTPException) as err:
        await world.service.compact(T, PROCEED)
    assert "already running" in err.value.detail
    live = world.service._index.live[T]
    pair = live.record.state.pair
    assert pair is not None
    pair.sending, live.effects_running = True, True
    with pytest.raises(HTTPException) as err:
        await world.service.compact(T, PROCEED, force=True)
    assert "is being sent; retry" in err.value.detail
    pair.sending, live.effects_running = False, False
    await world.service.compact(T, PARK, force=True)
    replaced = world.watch().state.pair
    assert replaced is not None and replaced.grounding is PARK
    assert replaced.forced_status is None, "a running target is not forced past"
    assert any(
        "replaced by a forced command" in line for line in world.watch().state.log
    )


async def test_a_forced_compact_of_a_running_target_still_fails_on_a_later_stop(
    world: World,
) -> None:
    sid = claude(world, SessionStatus.RUNNING)
    await world.service.start_watch(sid, L)
    await world.service.compact(sid, PROCEED, force=True)
    assert world.deliver.texts(sid) == ["/compact"]
    pair = world.watch(sid).state.pair
    assert pair is not None and pair.forced_status is None
    world.status(sid, SessionStatus.INTERRUPTED)
    await world.idle()
    assert world.deliver.texts(sid) == ["/compact"]
    assert world.watch(sid).state.pair is None
    assert any("pair-failed" in text for text in world.deliver.texts(L))


async def test_a_refused_forced_compact_keeps_the_pair_in_flight(world: World) -> None:
    sid = claude(world, SessionStatus.RUNNING)
    await world.service.start_watch(sid, L)
    await world.service.compact(sid, PROCEED)
    world.deliver.results = [HTTPException(409, "no")]
    with pytest.raises(HTTPException) as err:
        await world.service.compact(sid, PROCEED, force=True)
    assert "send: refused" in err.value.detail
    assert world.service._index.live[sid].record.state.pair is not None
    assert world.watch(sid).state.pair is not None


async def test_a_forced_park_replaces_a_pair_in_flight(world: World) -> None:
    await world.start_watch()
    world.status(T, SessionStatus.RUNNING)
    await world.idle()
    await world.service.compact(T, PROCEED)
    assert world.watch().state.pair is not None
    await world.service.park(T, ContextWatchParkLevel.FIRST, force=True)
    assert world.watch().state.pair is None
    assert world.watch().effective_phase().phase is PARKING
    assert any(
        "replaced by a forced command" in line for line in world.watch().state.log
    )


async def test_a_forced_self_compact_replaces_its_pending_pair(world: World) -> None:
    sid = claude(world, SessionStatus.RUNNING)
    await world.service.start_watch(sid, sid)
    await world.service.compact(sid, PROCEED, own_turn=True)
    with pytest.raises(HTTPException):
        await world.service.compact(sid, PROCEED, own_turn=True)
    await world.service.compact(sid, PROCEED, own_turn=True, force=True)
    assert world.deliver.texts(sid) == ["/compact", "/compact"]
    world.status(sid, SessionStatus.IDLE)
    await world.idle()
    assert world.deliver.texts(sid) == ["/compact", "/compact", G]


async def test_a_forced_self_compact_from_waiting_input_waits_for_its_turn(
    world: World,
) -> None:
    sid = claude(world, SessionStatus.WAITING_INPUT)
    await world.service.start_watch(sid, sid)
    await world.service.compact(sid, PROCEED, own_turn=True, force=True)
    assert world.deliver.texts(sid) == ["/compact"]
    pair = world.watch(sid).state.pair
    assert pair is not None and pair.forced_status is None
    world.service._index.enqueue(sid)
    await world.idle()
    assert world.deliver.texts(sid) == ["/compact"]
    world.status(sid, SessionStatus.IDLE)
    await world.idle()
    assert world.deliver.texts(sid) == ["/compact", G]


async def test_force_does_not_reach_a_gone_target(world: World) -> None:
    await world.start_watch()
    world.status(T, SessionStatus.EXITED)
    for command in (
        world.service.compact(T, PROCEED, force=True),
        world.service.park(T, ContextWatchParkLevel.FIRST, force=True),
    ):
        with pytest.raises(HTTPException) as err:
            await command
        assert "is gone" in err.value.detail
    assert world.deliver.calls == []


async def test_force_goes_ahead_inside_the_window_after_a_pair(world: World) -> None:
    sid = claude(world)
    await world.service.start_watch(sid, L)
    await world.service.compact(sid, PROCEED)
    with pytest.raises(HTTPException) as err:
        await world.service.compact(sid, PROCEED)
    assert "just now" in err.value.detail
    await world.service.compact(sid, PROCEED, force=True)
    assert world.deliver.texts(sid) == ["/compact", G, "/compact", G]


async def test_force_schedules_the_grounding_past_an_unconfirmed_compact(
    world: World,
) -> None:
    sid = claude(world)
    await world.service.start_watch(sid, L)
    world.hang_the_next_send()
    result = await world.service.compact(sid, PROCEED, force=True)
    assert (result.compact, result.grounding) == ("unknown", "delivered")
    assert any("unconfirmed /compact" in line for line in world.watch(sid).state.log)


async def test_force_parks_a_stopped_target_and_records_an_unconfirmed_request(
    world: World,
) -> None:
    await world.start_watch()
    world.status(T, SessionStatus.ERROR)
    await world.service.park(T, ContextWatchParkLevel.FIRST, force=True)
    assert world.deliver.calls
    assert world.watch().effective_phase().phase is PARKING
    await world.service.set_phase(T, NORMAL)
    world.hang_the_next_send()
    result = await world.service.park(T, ContextWatchParkLevel.FIRST, force=True)
    assert result.park == "unknown"
    assert world.watch().effective_phase().phase is PARKING
    assert any("unconfirmed park request" in line for line in world.watch().state.log)


# ---- status --------------------------------------------------------------------------------------------


async def test_status_reports_usage_phase_and_the_compaction_note(world: World) -> None:
    await world.start_watch()
    status = world.service.get_watch(T)
    assert status.usage is None and status.compaction is not None
    assert (status.compaction.command, status.compaction.note) == (
        "/compact",
        "Context compacted",
    )
    assert status.compaction.noted_at is None
    assert status.compaction.self_compact_allow_rule is None
    world.usage(T, 0.5)
    await world.service.set_phase(T, PARKING, PROCEED)
    world.t += 5
    world.runtime.storage.append_event(
        EventRecord(
            session_id=T,
            ts=datetime.fromtimestamp(world.t, UTC),
            kind=EventKind.SYSTEM_NOTE,
            text="Context compacted · 1234 tokens",
            metadata={},
            sequence=1,
        )
    )
    status = world.service.get_watch(T)
    assert status.usage is not None and status.usage.pct == 0.5
    assert status.compaction is not None and status.compaction.noted_at is not None
    assert status.phase.phase is PARKING and status.status == "idle"


async def test_status_carries_the_allow_rule_the_agent_declares(world: World) -> None:
    sid = claude(world)
    await world.service.start_watch(sid, L)
    compaction = world.service.get_watch(sid).compaction
    assert compaction is not None
    assert compaction.self_compact_allow_rule == "Bash({command}:*)"


async def test_status_of_a_session_that_cannot_be_compacted_has_no_compaction(
    world: World,
) -> None:
    world.session("tmux-one", transport="tmux")
    await world.service.start_watch("tmux-one", L)
    assert world.service.get_watch("tmux-one").compaction is None


async def test_deleting_a_session_through_the_runtime_ends_its_watch_mid_send(
    world: World,
) -> None:
    await world.start_watch()
    world.deliver.gate = asyncio.Event()
    world.usage(T, 0.65)
    await world.settle()
    assert world.service._index.live[T].effects_running
    world.status(T, SessionStatus.EXITED)
    await world.runtime.delete(T)
    assert T not in world.service._index.live
    world.deliver.gate.set()
    await world.idle()
    assert world.runtime.storage.context_watches.get(T) is None


async def test_an_agents_own_compact_command_is_the_one_sent(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    for backend in ("codex", "claude_code"):
        monkeypatch.setattr(
            world.runtime.registry.get(backend), "compact_command", "/condense"
        )
    await world.start_watch()
    world.quiet_since(T, 1000)
    await world.service.compact(T, PROCEED)
    await world.idle()
    assert world.deliver.texts(T)[0] == "/condense"
    sid = claude(world)
    await world.service.start_watch(sid, L)
    await world.service.compact(sid, PROCEED)
    assert world.deliver.texts(sid)[0] == "/condense"


async def test_a_running_targets_failed_pair_names_the_agents_command(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        world.runtime.registry.get("claude_code"), "compact_command", "/condense"
    )
    sid = claude(world, status=SessionStatus.RUNNING)
    await world.service.start_watch(sid, L)
    await world.service.compact(sid, PROCEED)
    world.status(sid, SessionStatus.ERROR)
    await world.idle()
    assert world.deliver.levels() == ["pair-failed"]
    assert "/condense went out" in world.deliver.calls[-1][1]


def test_a_state_only_publish_leaves_the_session_list_alone(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    runtime = SessionRuntime(settings, Storage(settings.database_path))
    runtime.publish_session_state_only(T)
    assert T in runtime._dirty_session_states and not runtime._session_list_dirty
    assert runtime._broadcast_wake.is_set()


async def test_a_failing_evaluation_does_not_stop_the_other_watches(
    world: World,
) -> None:
    world.session("other")
    await world.service.start_watch("other", L)
    await world.start_watch()
    original = world.service._evaluate

    def flaky(sid: str) -> None:
        if sid == "other":
            raise RuntimeError("boom")
        original(sid)

    world.service._evaluate = flaky  # type: ignore[method-assign]
    world.usage("other", 0.9)
    world.usage(T, 0.9)
    await world.idle()
    assert world.deliver.levels() == ["second"]


# ---- commands, failed sends and shutdown ---------------------------------------------------------


async def test_a_hold_is_refused_while_a_pair_is_in_flight_and_allowed_after(
    world: World,
) -> None:
    await world.start_watch()
    world.status(T, SessionStatus.RUNNING)
    await world.idle()
    await world.service.compact(T, PROCEED)
    with pytest.raises(HTTPException) as err:
        await world.service.set_phase(T, USER_HELD)
    assert err.value.status_code == 409 and "in flight" in err.value.detail
    await world.service.set_phase(T, ContextWatchPhase.DEFERRED)
    world.status(T, SessionStatus.IDLE)
    world.quiet_since(T, 1000)
    await world.idle()
    while world.watch().state.pair is not None:
        await world.fire()
    # No pair, phase compacting: a lead holds after a second pair-stalled.
    status = await world.service.set_phase(T, USER_HELD)
    assert status.phase.phase is USER_HELD


async def test_low_usage_is_still_dropped_after_a_compaction_re_armed_the_watch(
    world: World,
) -> None:
    await world.start_watch()
    world.usage(T, 0.65)
    await world.idle()
    await world.service.set_phase(T, COMPACTING, PROCEED)
    world.t += 5
    world.usage(T, 0.2)
    await world.idle()
    watch = world.watch()
    assert watch.state.cycle is ARMED and watch.state.cycle_id == 2
    assert watch.state.phase.phase is COMPACTING, "the raw phase is stale"
    evaluations = spy_evaluations(world)
    world.usage(T, 0.21)
    await world.idle()
    assert evaluations == []


async def test_an_unexpected_failure_after_a_send_ends_the_pair(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await world.start_watch()
    world.quiet_since(T, 1000)

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(machine, "send_result", boom)
    await world.service.compact(T, PROCEED)
    await world.idle()
    assert world.watch().state.pair is None
    assert world.deliver.levels() == ["pair-failed"]
    assert "the send failed unexpectedly" in world.deliver.calls[-1][1]
    assert world.deliver.texts(T) == ["/compact"], "nothing was sent again"


async def test_the_alert_that_reports_a_failed_send_runs_inside_the_same_effects_task(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await world.start_watch()
    world.quiet_since(T, 1000)
    running: list[bool] = []

    def watch_effects(sid: str, text: str) -> None:
        if "level=pair-failed" in text:
            running.append(world.service._index.live[T].effects_running)

    world.deliver.on_send = watch_effects
    monkeypatch.setattr(
        machine, "send_result", lambda *a, **k: (_ for _ in ()).throw(RuntimeError())
    )
    await world.service.compact(T, PROCEED)
    await world.idle()
    assert running == [True]


async def test_a_timeout_raised_by_the_delivery_itself_is_a_refusal(
    world: World,
) -> None:
    await world.start_watch()
    world.deliver.results = [TimeoutError("inner")]
    world.usage(T, 0.65)
    await world.idle()
    assert world.watch().state.cycle is ARMED
    assert world.timers.due() == [world.t + ALERT_RETRY_SEC]


async def test_commands_refuse_while_the_backend_is_stopping(world: World) -> None:
    await world.start_watch()
    await world.service.stop()
    for call in (
        world.service.set_phase(T, NORMAL),
        world.service.compact(T, PROCEED),
        world.service.park(T, ContextWatchParkLevel.FIRST),
        world.service.stop_watch(T),
    ):
        with pytest.raises(HTTPException) as err:
            await call
        assert err.value.status_code == 503
    world.usage(T, 0.9)
    await world.settle()
    assert world.deliver.calls == []


async def test_a_watch_whose_session_is_missing_loses_its_row_at_the_next_look(
    world: World,
) -> None:
    await world.start_watch()
    world.runtime.storage.connection.execute("DELETE FROM sessions WHERE id = ?", (T,))
    world.runtime.storage.connection.commit()
    world.service._index.enqueue(T)
    await world.idle()
    assert world.runtime.storage.context_watches.get(T) is None
    assert T not in world.service._index.live


# ---- the compaction note, commands next to alerts, and what the status shows ----------


def _compaction_note(world: World, sid: str, at: float) -> None:
    world.runtime.storage.append_event(
        EventRecord(
            session_id=sid,
            ts=datetime.fromtimestamp(at, UTC),
            kind=EventKind.SYSTEM_NOTE,
            text="Context compacted",
            metadata={},
            sequence=0,
        )
    )


async def test_the_note_of_a_deferred_pair_counts_after_its_grounding_restamps_the_phase(
    world: World,
) -> None:
    await world.start_watch()
    world.usage(T, 0.65)
    await world.idle()
    world.quiet_since(T, 1000)

    def on_send(sid: str, text: str) -> None:
        if sid == T and text == "/compact":
            world.t += 20
            _compaction_note(world, T, world.t)

    world.deliver.on_send = on_send
    await world.service.compact(T, PROCEED)
    await world.idle()
    await world.fire()
    assert world.deliver.texts(T) == ["/compact", G]
    noted = world.service.get_watch(T).compaction
    assert noted is not None and noted.noted_at is not None
    await world.reopen()
    reopened = world.service.get_watch(T).compaction
    assert reopened is not None and reopened.noted_at == noted.noted_at


async def test_the_note_of_a_running_claude_target_counts_after_its_grounding(
    world: World,
) -> None:
    sid = claude(world, status=SessionStatus.RUNNING)
    await world.service.start_watch(sid, L)
    await world.service.compact(sid, PROCEED)
    world.t += 20
    _compaction_note(world, sid, world.t)
    world.status(sid, SessionStatus.IDLE)
    world.quiet_since(sid, 1000)
    await world.idle()
    assert world.deliver.texts(sid) == ["/compact", G]
    noted = world.service.get_watch(sid).compaction
    assert noted is not None and noted.noted_at is not None


def _commands(world: World, sid: str) -> dict[str, Callable[[], Awaitable[Any]]]:
    return {
        "hold": lambda: world.service.set_phase(sid, USER_HELD),
        "park": lambda: world.service.park(sid, ContextWatchParkLevel.FIRST),
        "compact": lambda: world.service.compact(sid, PROCEED),
    }


@pytest.mark.parametrize("command", ["hold", "park", "compact"])
async def test_a_command_is_not_refused_while_only_an_alert_is_being_sent(
    world: World, command: str
) -> None:
    await world.start_watch()
    world.deliver.gate = asyncio.Event()
    world.usage(T, 0.65)
    await world.settle()
    assert world.service._index.live[T].effects_running
    world.quiet_since(T, 1000)
    running = asyncio.ensure_future(_commands(world, T)[command]())
    await world.settle()
    world.deliver.gate.set()
    await running
    await world.idle()
    expected = {"hold": USER_HELD, "park": PARKING, "compact": COMPACTING}[command]
    assert world.watch().effective_phase().phase is expected


@pytest.mark.parametrize("command", ["hold", "park", "compact"])
async def test_a_command_during_a_running_command_says_so(
    world: World, command: str
) -> None:
    sid = claude(world)
    await world.service.start_watch(sid, L)
    world.deliver.gate = asyncio.Event()
    first = asyncio.ensure_future(world.service.compact(sid, PROCEED))
    await world.settle()
    assert world.service._index.live[sid].command_running
    with pytest.raises(HTTPException) as err:
        await asyncio.wait_for(_commands(world, sid)[command](), 5)
    assert err.value.status_code == 409 and f"command on {sid}" in err.value.detail
    world.deliver.gate.set()
    await first


async def test_the_pair_goes_out_before_an_alert_that_waits_on_the_lead(
    world: World,
) -> None:
    await world.start_watch()
    world.usage(T, 0.65)
    await world.idle()
    world.status(T, SessionStatus.RUNNING)
    await world.idle()
    await world.service.compact(T, PROCEED)
    await world.idle()
    await world.service.stop()
    world.usage(T, 0.75)
    world.status(T, SessionStatus.IDLE)
    world.quiet_since(T, 1000)
    await world.reopen()
    await world.idle()
    assert world.deliver.calls[0][:2] == (T, "/compact")
    assert world.deliver.levels()[0] == "second"


async def test_clearing_a_prompt_that_does_not_exist_is_refused(world: World) -> None:
    await world.start_watch(prompts={"alert": "{pct}"})
    with pytest.raises(HTTPException) as err:
        await world.service.update_watch(T, prompts={"alrt": None})
    assert err.value.status_code == 422 and "unknown prompt" in err.value.detail
    assert world.service.get_watch(T).config.prompts == {"alert": "{pct}"}


async def test_the_status_phase_shows_iso_times_and_no_internals(world: World) -> None:
    await world.start_watch()
    assert world.service.get_watch(T).phase.phase_at is None
    status = await world.service.set_phase(T, ContextWatchPhase.DEFERRED)
    dumped = status.model_dump(mode="json")["phase"]
    assert set(dumped) == {"phase", "grounding", "phase_at"}
    assert datetime.fromisoformat(dumped["phase_at"]) == datetime.fromtimestamp(
        world.t, UTC
    )


async def test_a_grounding_only_compact_keeps_the_note_of_the_compaction_already_done(
    world: World,
) -> None:
    await world.start_watch()
    world.usage(T, 0.65)
    await world.idle()
    await world.service.park(T, ContextWatchParkLevel.FIRST)
    world.t += 50
    _compaction_note(world, T, world.t)
    world.t += 50
    world.quiet_since(T, 1000)
    assert world.service.get_watch(T).compaction.noted_at is not None  # type: ignore[union-attr]
    await world.service.compact(T, PROCEED, grounding_only=True)
    await world.idle()
    assert world.deliver.texts(T)[-1] == G
    assert world.service.get_watch(T).compaction.noted_at is not None  # type: ignore[union-attr]


async def test_a_grounding_only_compact_of_a_claude_target_keeps_that_note_too(
    world: World,
) -> None:
    sid = claude(world)
    await world.service.start_watch(sid, L)
    await world.service.park(sid, ContextWatchParkLevel.FIRST)
    world.t += 50
    _compaction_note(world, sid, world.t)
    world.t += 50
    await world.service.compact(sid, PROCEED, grounding_only=True)
    await world.idle()
    assert world.deliver.texts(sid)[-1] == G
    assert world.service.get_watch(sid).compaction.noted_at is not None  # type: ignore[union-attr]


async def test_a_grounding_only_compact_of_a_running_claude_target_keeps_that_note(
    world: World,
) -> None:
    sid = claude(world, status=SessionStatus.RUNNING)
    await world.service.start_watch(sid, L)
    await world.service.park(sid, ContextWatchParkLevel.FIRST)
    world.t += 50
    _compaction_note(world, sid, world.t)
    world.t += 50
    await world.service.compact(sid, PROCEED, grounding_only=True)
    pair = world.watch(sid).state.pair
    assert pair is not None and pair.after_compact
    world.status(sid, SessionStatus.IDLE)
    world.quiet_since(sid, 1000)
    await world.idle()
    assert world.deliver.texts(sid)[-1] == G
    assert world.watch(sid).state.pair is None
    noted = world.service.get_watch(sid).compaction
    assert noted is not None and noted.noted_at is not None
    await world.reopen()
    reopened = world.service.get_watch(sid).compaction
    assert reopened is not None and reopened.noted_at == noted.noted_at
