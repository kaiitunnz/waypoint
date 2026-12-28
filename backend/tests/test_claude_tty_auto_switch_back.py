"""The optional timer that switches a claude_tty session back by itself after a
safeguard switch."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from claude_tty_model_pane import ENTER, ESC, UP, FakePane, attach
from claude_tty_transcripts import FedSource, jsonl
from test_claude_model_fallback import make_runtime, picked, session_of, switched
from waypoint.backends.claude_tty.auto_switch_back import AutoSwitchBack
from waypoint.backends.claude_tty.plugin import (
    ClaudeTtyPlugin,
    ClaudeTtyPluginConfig,
)
from waypoint.backends.claude_tty.tailer import TranscriptTailer
from waypoint.runtime import SessionRuntime
from waypoint.schemas import SessionStatus

COMPACTED = {"type": "system", "subtype": "compact_boundary", "compactMetadata": {}}


@pytest.fixture(autouse=True)
def _no_cli_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "waypoint.backends.claude_tty.plugin.detect_claude_cli_version",
        lambda *_args: None,
    )


@pytest.fixture(autouse=True)
def _timer_on(monkeypatch: pytest.MonkeyPatch) -> None:
    config = ClaudeTtyPluginConfig(auto_switch_back=True)
    monkeypatch.setattr(ClaudeTtyPlugin, "_config", lambda _self, _runtime: config)


@pytest.fixture
def restart(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    mock = AsyncMock(return_value=True)
    monkeypatch.setattr(ClaudeTtyPlugin, "_restart_with_args", mock)
    return mock


def _plugin(runtime: SessionRuntime) -> ClaudeTtyPlugin:
    plugin = runtime.registry.get("claude_tty")
    assert isinstance(plugin, ClaudeTtyPlugin)
    return plugin


async def _read(runtime: SessionRuntime, *records: dict[str, Any]) -> None:
    source = FedSource()
    tailer = TranscriptTailer(
        session_id="s1", source=source, runtime=runtime, plugin=_plugin(runtime)
    )
    source.feed(jsonl(*records))
    await tailer._drain()
    await runtime.update_session_fields("s1", status=SessionStatus.IDLE)


def _switch_back(runtime: SessionRuntime) -> AutoSwitchBack:
    return AutoSwitchBack("s1", runtime, _plugin(runtime))


def _state(runtime: SessionRuntime) -> dict[str, Any]:
    return session_of(runtime).transport_state["auto_switch_back"]


def _notes(runtime: SessionRuntime) -> list[str]:
    return [event.text for event in runtime.storage.list_events("s1")]


async def test_a_compaction_brings_the_chosen_model_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: AsyncMock
) -> None:
    runtime = make_runtime(tmp_path)
    await _read(runtime, switched(), COMPACTED)
    pane = attach(monkeypatch, runtime, FakePane())

    await _switch_back(runtime).attempt()
    await _read(runtime, picked("Opus 5.6"))

    assert pane.sent == [b"/model ", ENTER, UP, UP, UP, UP, b"s", ENTER]
    session = session_of(runtime)
    assert (session.model, session.fallback_model) == ("opus", None)
    assert "Switched back to Opus 5.6" in _notes(runtime)
    restart.assert_not_awaited()


async def test_a_switch_waits_before_trying(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    await _read(runtime, switched())
    pane = attach(monkeypatch, runtime, FakePane())

    await _switch_back(runtime).attempt()

    assert pane.sent == []
    wait = datetime.fromisoformat(_state(runtime)["next_try_at"]) - datetime.now(UTC)
    assert timedelta(minutes=29) < wait <= timedelta(minutes=30)


async def test_a_pick_that_fails_is_noted_and_waits_longer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: AsyncMock
) -> None:
    runtime = make_runtime(tmp_path)
    await _read(runtime, switched(), COMPACTED)
    # The selector never opens.
    pane = attach(monkeypatch, runtime, FakePane(opens=False))

    await _switch_back(runtime).attempt()
    await _switch_back(runtime).attempt()

    assert pane.sent == [b"/model ", ENTER, b"\x15"]
    assert _state(runtime)["attempts"] == 1
    assert any(
        "Could not switch this session back to Opus 5.6" in note
        for note in _notes(runtime)
    )
    assert session_of(runtime).fallback_model == "claude-opus-5"
    restart.assert_not_awaited()


async def test_a_session_that_cannot_take_the_pick_is_not_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: AsyncMock
) -> None:
    runtime = make_runtime(tmp_path)
    await _read(runtime, switched(), COMPACTED)
    pane = attach(monkeypatch, runtime, FakePane(idle="model_command_typed_ansi"))

    await _switch_back(runtime).attempt()

    assert pane.sent == []
    assert _state(runtime)["attempts"] == 0
    restart.assert_not_awaited()


async def test_one_attempt_runs_at_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: AsyncMock
) -> None:
    runtime = make_runtime(tmp_path)
    await _read(runtime, switched(), COMPACTED)
    pane = attach(
        monkeypatch, runtime, FakePane(selector="model_picker_default", cursor=0)
    )
    switch_back = _switch_back(runtime)

    switch_back.poll()
    switch_back.poll()
    running = _plugin(runtime)._switch_backs["s1"]
    await running

    assert pane.sent.count(b"/model ") == 1
    assert ESC not in pane.sent


async def test_shutting_down_stops_a_running_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    started = asyncio.Event()

    async def attempt() -> None:
        started.set()
        await asyncio.Event().wait()

    plugin = _plugin(runtime)
    plugin.start_switch_back("s1", attempt)
    await started.wait()
    task = plugin._switch_backs["s1"]

    await plugin.shutdown(runtime)

    assert task.cancelled()


async def test_the_timer_off_types_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    await _read(runtime, switched(), COMPACTED)
    off = ClaudeTtyPluginConfig(auto_switch_back=False)
    monkeypatch.setattr(ClaudeTtyPlugin, "_config", lambda _self, _runtime: off)
    pane = attach(monkeypatch, runtime, FakePane())

    _switch_back(runtime).poll()

    assert "s1" not in _plugin(runtime)._switch_backs or (
        _plugin(runtime)._switch_backs["s1"].done()
    )
    assert pane.sent == []


@pytest.mark.parametrize(
    "enabled, model, extra",
    [
        (False, "claude-sonnet-5-5", None),
        (True, "opus", {"switchModelsOnFlag": True}),
        (
            True,
            "claude-sonnet-5-5",
            {
                "switchModelsOnFlag": True,
                "env": {
                    "ANTHROPIC_CUSTOM_MODEL_OPTION": "claude-sonnet-5-5",
                    "ANTHROPIC_CUSTOM_MODEL_OPTION_NAME": "Sonnet 5.5",
                },
            },
        ),
    ],
    ids=["off", "alias", "version"],
)
def test_the_launch_args_follow_the_setting_and_the_model(
    enabled: bool,
    model: str,
    extra: dict[str, Any] | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin = ClaudeTtyPlugin()
    config = ClaudeTtyPluginConfig(auto_switch_back=enabled)
    monkeypatch.setattr(ClaudeTtyPlugin, "_config", lambda _self, _runtime: config)
    launch = ["--resume", "t", "--model", model]

    args = plugin._launch_command_args(make_runtime(tmp_path), launch, "s1")

    assert args[: len(launch)] == launch
    added = args[len(launch) :]
    assert (json.loads(added[1]) if added else None) == extra


def test_a_session_keeping_its_own_settings_gets_none(tmp_path: Path) -> None:
    plugin = ClaudeTtyPlugin()
    launch = ["--settings", "{}", "--model", "opus"]

    assert plugin._launch_command_args(make_runtime(tmp_path), launch, "s1") == launch
