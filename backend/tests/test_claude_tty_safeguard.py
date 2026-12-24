"""Switch-back tick of claude_tty safeguard fallback, against captured screens."""

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from waypoint.backends.claude_tty.plugin import ClaudeTtyPluginConfig
from waypoint.backends.claude_tty.safeguard import (
    STATE_KEY,
    FallbackState,
    SafeguardSwitch,
)
from waypoint.schemas import SessionRecord, SessionSource, SessionStatus

FIXTURES = Path(__file__).parent / "fixtures" / "claude_tty_pane"


def _load(name: str) -> str:
    return (FIXTURES / name).read_text()


def _session(*, attempts: int = 1, next_try_at: str | None = None) -> SessionRecord:
    now = datetime.now(UTC)
    state: dict[str, Any] = {
        "tmux_pane": "%0",
        "safeguard_fallback": FallbackState(
            "sonnet", "fable", attempts, next_try_at, True
        ).to_dict(),
    }
    return SessionRecord(
        id="sess-1",
        backend="claude_tty",
        source=SessionSource.MANAGED,
        transport="claude_tty",
        title="test",
        cwd="/tmp",
        status=SessionStatus.IDLE,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/tmp/raw.log",
        structured_log_path="/tmp/events.jsonl",
        transport_state=state,
        model="sonnet",
    )


def _runtime(session: SessionRecord, snapshots: list[str]) -> tuple[MagicMock, Any]:
    queue = list(snapshots)

    async def _snapshot(_target: str) -> str:
        return queue.pop(0) if len(queue) > 1 else queue[0]

    runtime = MagicMock()
    runtime.storage.get_session.return_value = session
    runtime.tmux.capture_snapshot = AsyncMock(side_effect=_snapshot)
    runtime.tmux.send_bytes = AsyncMock()
    runtime.update_session_fields = AsyncMock()
    runtime._record_system_event = AsyncMock()
    runtime.registry.plugin_for.return_value = MagicMock(id="claude_tty")
    runtime.settings.plugin_config.return_value = ClaudeTtyPluginConfig(
        safeguard_fallback=True
    )
    lock = asyncio.Lock()
    runtime.transport_for.return_value = MagicMock(_input_lock=lambda _s: lock)
    return runtime, lock


def _plugin(runtime: MagicMock) -> MagicMock:
    plugin = MagicMock()
    plugin._config.return_value = ClaudeTtyPluginConfig(safeguard_fallback=True)
    plugin._pending_approvals = {}
    plugin.unsubmitted = {}
    return plugin


@pytest.mark.asyncio
async def test_tick_moves_picker_to_chosen_model_with_s_and_clears_state() -> None:
    session = _session()
    # pre-lock check, in-lock check, picker (Fable selected), picker (Sonnet
    # selected after Down), confirm after s, composer back.
    runtime, _ = _runtime(
        session,
        [
            _load("ready.txt"),
            _load("ready.txt"),
            _load("safeguard_model_picker.txt"),
            "\n".join(
                line.replace("❯ 3.  Fable 5.2", "   3.  Fable 5.2").replace(
                    "    4.  Sonnet 5.6 ✔", "  ❯ 4.  Sonnet 5.6 ✔"
                )
                for line in _load("safeguard_model_picker.txt").splitlines()
            ),
            _load("safeguard_switch_confirm.txt"),
            _load("ready.txt"),
        ],
    )
    switch = SafeguardSwitch("sess-1", runtime, _plugin(runtime), poll_seconds=0)
    await switch.tick()

    keys = [c.args[1] for c in runtime.tmux.send_bytes.call_args_list]
    assert keys == [b"/model", b"\r", b"\x1b[B", b"s", b"\r"]
    saved = runtime.update_session_fields.call_args.kwargs["transport_state"][STATE_KEY]
    assert saved["on_fallback"] is False
    runtime._record_system_event.assert_not_called()


@pytest.mark.asyncio
async def test_tick_waits_for_the_send_lock() -> None:
    session = _session()
    runtime, lock = _runtime(session, [_load("ready.txt")])
    switch = SafeguardSwitch("sess-1", runtime, _plugin(runtime), poll_seconds=0)
    async with lock:
        task = asyncio.create_task(switch.tick())
        await asyncio.sleep(0.01)
        runtime.tmux.send_bytes.assert_not_called()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_failed_tick_recovers_and_backs_off() -> None:
    session = _session(attempts=1)
    # Picker never opens: /model leaves the composer up, so the pass fails.
    runtime, _ = _runtime(
        session, [_load("ready.txt"), _load("ready.txt"), _load("ready.txt")]
    )
    switch = SafeguardSwitch("sess-1", runtime, _plugin(runtime), poll_seconds=0)
    await switch.tick()

    saved = runtime.update_session_fields.call_args.kwargs["transport_state"][STATE_KEY]
    assert saved["attempts"] == 2
    due = datetime.fromisoformat(saved["next_try_at"])
    assert timedelta(minutes=50) < due - datetime.now(UTC) <= timedelta(hours=1)
    sharp_note = runtime._record_system_event.call_args.args[1]
    assert "Could not switch" in sharp_note


@pytest.mark.asyncio
async def test_tick_does_nothing_before_next_try_and_when_config_off() -> None:
    session = _session(
        next_try_at=(datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    )
    runtime, _ = _runtime(session, [])
    switch = SafeguardSwitch("sess-1", runtime, _plugin(runtime), poll_seconds=0)
    await switch.tick()
    runtime.tmux.capture_snapshot.assert_not_called()

    session.status = SessionStatus.RUNNING
    session.transport_state[STATE_KEY]["next_try_at"] = None
    runtime, _ = _runtime(session, [])
    switch = SafeguardSwitch("sess-1", runtime, _plugin(runtime), poll_seconds=0)
    await switch.tick()
    runtime.tmux.capture_snapshot.assert_not_called()


@pytest.mark.asyncio
async def test_find_failure_recovers_and_does_not_press_s_on_wrong_screen() -> None:
    session = _session(attempts=3)
    runtime, _ = _runtime(
        session,
        [_load("ready.txt"), _load("ready.txt"), _load("ready.txt")],
    )
    switch = SafeguardSwitch("sess-1", runtime, _plugin(runtime), poll_seconds=0)
    await switch.tick()
    saved = runtime.update_session_fields.call_args.kwargs["transport_state"][STATE_KEY]
    assert saved["on_fallback"] is True and saved["attempts"] == 4
    note = runtime._record_system_event.call_args.args[1]
    assert "Use /model" in note


@pytest.mark.asyncio
async def test_slow_picker_is_waited_for() -> None:
    session = _session()
    ready = _load("ready.txt")
    runtime, _ = _runtime(
        session,
        [ready, ready, ready, ready, _load("safeguard_model_picker.txt")]
        + [_load("safeguard_switch_confirm.txt"), ready],
    )
    switch = SafeguardSwitch("sess-1", runtime, _plugin(runtime), poll_seconds=0)
    session.model = "fable"
    runtime.storage.get_session.return_value = session
    session.transport_state[STATE_KEY] = FallbackState("fable", "sonnet").to_dict()

    await switch.tick()

    keys = [c.args[1] for c in runtime.tmux.send_bytes.call_args_list]
    assert keys == [b"/model", b"\r", b"s", b"\r"]


@pytest.mark.asyncio
async def test_picker_closed_without_choosing_is_a_failure() -> None:
    ready = _load("ready.txt")
    runtime, _ = _runtime(
        _session(), [ready, ready, _load("safeguard_model_picker.txt"), ready]
    )
    switch = SafeguardSwitch("sess-1", runtime, _plugin(runtime), poll_seconds=0)

    await switch.tick()

    saved = runtime.update_session_fields.call_args.kwargs["transport_state"][STATE_KEY]
    assert saved["on_fallback"] is True and saved["attempts"] == 2


@pytest.mark.asyncio
async def test_no_esc_on_a_dialog_the_switch_did_not_open() -> None:
    ready = _load("ready.txt")
    runtime, _ = _runtime(_session(), [ready, ready, _load("safeguard_flag_popup.txt")])
    switch = SafeguardSwitch("sess-1", runtime, _plugin(runtime), poll_seconds=0)

    await switch.tick()

    keys = [c.args[1] for c in runtime.tmux.send_bytes.call_args_list]
    assert b"\x1b" not in keys


@pytest.mark.asyncio
async def test_giving_up_keeps_the_state_and_stops_trying() -> None:
    ready = _load("ready.txt")
    runtime, _ = _runtime(_session(attempts=3), [ready])
    switch = SafeguardSwitch(
        "sess-1", runtime, _plugin(runtime), poll_seconds=0, passes=2
    )
    await switch.tick()
    saved = runtime.update_session_fields.call_args.kwargs["transport_state"][STATE_KEY]
    assert saved["on_fallback"] is True and saved["attempts"] == 4

    runtime, _ = _runtime(_session(attempts=4), [ready])
    switch = SafeguardSwitch("sess-1", runtime, _plugin(runtime), poll_seconds=0)
    await switch.tick()
    runtime.tmux.send_bytes.assert_not_called()


@pytest.mark.asyncio
async def test_a_newly_picked_model_is_left_alone() -> None:
    session = _session()
    session.model = "opus"
    runtime, _ = _runtime(session, [_load("ready.txt")])
    switch = SafeguardSwitch("sess-1", runtime, _plugin(runtime), poll_seconds=0)

    await switch.tick()

    runtime.tmux.send_bytes.assert_not_called()
    state = runtime.update_session_fields.call_args.kwargs["transport_state"]
    assert STATE_KEY not in state
