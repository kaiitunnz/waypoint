"""The optional timer that switches a claude_tty session back by itself after a
safeguard switch."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from claude_tty_model_pane import (
    ENTER,
    ESC,
    UP,
    FakePane,
    attach,
    notes_of,
    plugin_of,
    read_records,
)
from claude_tty_transcripts import FedSource
from test_claude_model_fallback import make_runtime, picked, session_of, switched
from test_claude_tty_controls import (
    _follow,
    _launch_runtime,
    _make_session,
    _restart_runtime,
    _stub_lifecycle,
    _thread_info,
)
from waypoint.backends.base import SwitchBackOutcome
from waypoint.backends.claude_code.schemas import ClaudeThreadImportRequest
from waypoint.backends.claude_tty import plugin as plugin_module
from waypoint.backends.claude_tty import tailer as tailer_module
from waypoint.backends.claude_tty.auto_switch_back import AutoSwitchBack
from waypoint.backends.claude_tty.plugin import (
    ClaudeTtyPlugin,
    ClaudeTtyPluginConfig,
)
from waypoint.backends.claude_tty.tailer import TranscriptTailer
from waypoint.backends.events import IMPORTANT_VISIBILITY, VISIBILITY_METADATA_KEY
from waypoint.runtime import SessionRuntime
from waypoint.schemas import SessionCreateRequest, SessionRecord, SessionStatus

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


async def _read(runtime: SessionRuntime, *records: dict[str, Any]) -> None:
    await read_records(runtime, *records)
    await runtime.update_session_fields("s1", status=SessionStatus.IDLE)


def _switch_back(runtime: SessionRuntime) -> AutoSwitchBack:
    return AutoSwitchBack("s1", runtime, plugin_of(runtime))


def _state(runtime: SessionRuntime) -> dict[str, Any]:
    return session_of(runtime).transport_state["auto_switch_back"]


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
    assert "Switched back to Opus 5.6" in notes_of(runtime)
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
    [note] = [
        event
        for event in runtime.storage.list_events("s1")
        if "Could not switch this session back to Opus 5.6" in event.text
    ]
    # The Summary view shows it.
    assert note.metadata[VISIBILITY_METADATA_KEY] == IMPORTANT_VISIBILITY
    assert session_of(runtime).fallback_model == "claude-opus-5"
    restart.assert_not_awaited()


async def test_a_session_terminated_during_an_attempt_is_not_noted_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: AsyncMock
) -> None:
    runtime = make_runtime(tmp_path)
    await _read(runtime, switched(), COMPACTED)

    async def terminated(_session: SessionRecord) -> SwitchBackOutcome:
        runtime.storage.update_session("s1", status=SessionStatus.EXITED)
        return SwitchBackOutcome.FAILED

    transport = runtime.transport_for(session_of(runtime))
    monkeypatch.setattr(transport, "switch_back_in_place", terminated)

    await _switch_back(runtime).attempt()

    assert _state(runtime)["attempts"] == 0
    assert not any("Could not switch" in note for note in notes_of(runtime))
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
    # The selector never opens, so a second attempt would type again.
    pane = attach(monkeypatch, runtime, FakePane(opens=False))
    switch_back = _switch_back(runtime)

    switch_back.poll()
    switch_back.poll()
    await asyncio.gather(
        *(
            task
            for task in asyncio.all_tasks()
            if task.get_name().startswith("switch-back-")
        )
    )

    assert pane.sent.count(b"/model ") == 1
    assert ESC not in pane.sent
    # A finished attempt is not kept.
    assert plugin_of(runtime)._switch_backs == {}


async def test_shutting_down_stops_a_running_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    started = asyncio.Event()

    async def attempt() -> None:
        started.set()
        await asyncio.Event().wait()

    plugin = plugin_of(runtime)
    plugin.start_switch_back("s1", attempt)
    await started.wait()
    task = plugin._switch_backs["s1"]

    await plugin.shutdown(runtime)

    assert task.cancelled()


async def test_the_waits_grow_until_only_a_compaction_brings_a_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    await _read(runtime, switched(), COMPACTED)
    pane = attach(monkeypatch, runtime, FakePane())
    switch_back = _switch_back(runtime)

    for wait in (timedelta(minutes=30), timedelta(hours=1), timedelta(hours=2)):
        await switch_back.note_switch()
        due = datetime.fromisoformat(_state(runtime)["next_try_at"])
        assert wait - timedelta(minutes=1) < due - datetime.now(UTC) <= wait
    await switch_back.note_switch()

    assert (_state(runtime)["attempts"], _state(runtime)["next_try_at"]) == (4, None)
    await switch_back.attempt()
    assert pane.sent == []

    await switch_back.note_compaction()
    await switch_back.attempt()
    assert pane.sent[0] == b"/model "


async def test_a_compaction_between_switches_starts_the_count_again(
    tmp_path: Path,
) -> None:
    runtime = make_runtime(tmp_path)
    await _read(runtime, switched())
    runtime.storage.update_session("s1", fallback_model=None, resolved_model=None)

    await _read(runtime, COMPACTED)
    assert _state(runtime)["attempts"] == 0

    await _read(runtime, switched())
    assert _state(runtime)["attempts"] == 1


async def test_another_chosen_model_starts_the_count_again(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    await _read(runtime, switched(), switched())
    assert _state(runtime)["attempts"] == 2

    runtime.storage.update_session("s1", model="sonnet")
    await _switch_back(runtime).note_switch()

    assert _state(runtime)["attempts"] == 1


async def test_the_tailer_switches_an_idle_session_back_by_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: AsyncMock
) -> None:
    runtime = make_runtime(tmp_path)
    await _read(runtime, switched(), COMPACTED)
    pane = attach(monkeypatch, runtime, FakePane())
    monkeypatch.setattr(tailer_module, "_POLL_INTERVAL", 0.01)
    monkeypatch.setattr(tailer_module, "_DIALOG_POLL_INTERVAL", 0.01)
    monkeypatch.setattr(tailer_module, "_PANE_CHECK_INTERVAL", 3600.0)
    tailer = TranscriptTailer(
        session_id="s1",
        source=FedSource(),
        runtime=runtime,
        plugin=plugin_of(runtime),
    )

    loop = asyncio.create_task(tailer._loop())
    try:
        async with asyncio.timeout(10):
            while session_of(runtime).fallback_model is not None:
                await asyncio.sleep(0.01)
    finally:
        loop.cancel()

    assert b"s" in pane.sent
    restart.assert_not_awaited()


async def test_no_switch_back_starts_once_shutting_down(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    plugin = plugin_of(runtime)
    await plugin.shutdown(runtime)

    plugin.start_switch_back("s1", AsyncMock())

    assert "s1" not in plugin._switch_backs


async def test_every_launch_carries_the_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    session = _make_session(model="opus")
    runtime, _ = _restart_runtime(session)
    _follow(runtime, session)

    def settings(launched: MagicMock = runtime) -> Any:
        args = launched._command_for_backend.call_args.args[1]
        return json.loads(args[args.index("--settings") + 1])

    await plugin.create_session(
        runtime,
        SessionCreateRequest(backend="claude_code", cwd=str(tmp_path)),
        session_id="new",
        launch_target=None,
        title="new",
        raw_log=tmp_path / "raw.log",
        structured_log=tmp_path / "events.jsonl",
        git_meta=MagicMock(repo_name=None, branch=None),
        permission_mode=None,
        resolved_model="opus",
        resolved_effort=None,
    )
    assert settings() == {"switchModelsOnFlag": True}

    runtime._command_for_backend.reset_mock()
    await plugin._restart_with_args(runtime, session, effort="high")
    assert settings() == {"switchModelsOnFlag": True}

    runtime._command_for_backend.reset_mock()
    session.status = SessionStatus.EXITED
    await plugin.restore_session(runtime, session)
    assert settings() == {"switchModelsOnFlag": True}

    forking, _ = _launch_runtime()
    await plugin.fork_session(
        forking,
        session,
        new_session_id="fork-1",
        title="forked",
        raw_log=tmp_path / "raw.log",
        structured_log=tmp_path / "events.jsonl",
    )
    assert settings(forking) == {"switchModelsOnFlag": True}

    # A forked side question resumes its own thread.
    aside, _ = _launch_runtime()
    await plugin._launch_resumed_pane(
        aside, session, _make_session(model="opus"), "thread-aside"
    )
    assert settings(aside) == {"switchModelsOnFlag": True}

    info = _thread_info("imported")
    info.cwd = str(tmp_path)
    monkeypatch.setattr(
        plugin_module, "find_local_claude_thread", lambda *_args, **_kwargs: info
    )
    importing, _ = _launch_runtime()
    importing._generate_session_id.return_value = "imported-1"
    importing._session_dir.return_value = tmp_path
    importing.storage.list_sessions.return_value = []
    importing.seed_thread_history = AsyncMock(return_value=0)
    await plugin.import_thread(importing, ClaudeThreadImportRequest(thread_id="i"))
    assert settings(importing) == {"switchModelsOnFlag": True}


async def test_the_timer_off_types_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)
    await _read(runtime, switched(), COMPACTED)
    off = ClaudeTtyPluginConfig(auto_switch_back=False)
    monkeypatch.setattr(ClaudeTtyPlugin, "_config", lambda _self, _runtime: off)

    _switch_back(runtime).poll()

    assert "s1" not in plugin_of(runtime)._switch_backs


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

    args = plugin._with_switch_back_settings(make_runtime(tmp_path), launch, "s1")

    assert args[: len(launch)] == launch
    added = args[len(launch) :]
    assert (json.loads(added[1]) if added else None) == extra


@pytest.mark.parametrize("own", [["--settings", "{}"], ["--settings={}"]])
def test_a_session_keeping_its_own_settings_gets_none(
    own: list[str], tmp_path: Path
) -> None:
    plugin = ClaudeTtyPlugin()
    launch = [*own, "--model", "opus"]

    args = plugin._with_switch_back_settings(make_runtime(tmp_path), launch, "s1")

    assert args == launch
