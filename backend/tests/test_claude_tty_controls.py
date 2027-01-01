"""Unit tests for claude_tty control swaps, custom args, and thread import.

claude_tty has no in-process knobs: model/effort/permission-mode swaps all
relaunch the pane with ``--resume <thread>`` and a rebuilt flag set. These
tests cover the arg scrubber, the restart helper (running-restart with an
interruption note, starting guard, no-op short-circuit, flag rebuild), the
effort return contract, custom-arg validation, thread-discovery dedup, and the
resume-import path — all against fakes so no live TUI/tmux is needed.
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from waypoint.backends.base import ForkPlan
from waypoint.backends.bootstrap import build_default_registry
from waypoint.backends.claude_code.forking import ClaudeCut
from waypoint.backends.claude_code.model_fallback import (
    ModelSwitch,
    record_model_switch,
)
from waypoint.backends.claude_code.schemas import ClaudeThreadImportRequest
from waypoint.backends.claude_code.threads import ClaudeThreadInfo
from waypoint.backends.claude_tty import plugin as plugin_mod
from waypoint.backends.claude_tty.approval_hook import HOOK_STATE_KEY
from waypoint.backends.claude_tty.byte_source import transcript_path
from waypoint.backends.claude_tty.plugin import (
    ClaudeTtyPlugin,
    _PaneLaunch,
    _scrub_session_args,
    _validate_custom_args,
)
from waypoint.backends.tmux.adapter import TmuxError
from waypoint.runtime import SessionRuntime
from waypoint.schemas import (
    CommandCompletion,
    SessionCreateRequest,
    SessionRecord,
    SessionSource,
    SessionStatus,
)


def _make_session(
    *,
    session_id: str = "sess-1",
    status: SessionStatus = SessionStatus.IDLE,
    model: str | None = None,
    effort: str | None = None,
    permission_mode: str | None = None,
    launch_args: list[str] | None = None,
    thread_id: str | None = "thread-1",
    launch_env: dict[str, str] | None = None,
) -> SessionRecord:
    now = datetime.now(UTC)
    state: dict[str, object] = {
        "tmux_session": session_id,
        "tmux_window": "0",
        "tmux_pane": "%0",
        "launch_args": (
            launch_args if launch_args is not None else ["--session-id", "thread-1"]
        ),
    }
    if thread_id is not None:
        state["thread_id"] = thread_id
    return SessionRecord(
        id=session_id,
        backend="claude_tty",
        source=SessionSource.MANAGED,
        transport="claude_tty",
        title="test",
        cwd="/tmp",
        status=status,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/tmp/raw.log",
        structured_log_path="/tmp/structured.log",
        transport_state=state,
        model=model,
        effort=effort,
        permission_mode=permission_mode,
        launch_env=launch_env or {},
    )


def _restart_runtime(session: SessionRecord) -> tuple[MagicMock, MagicMock]:
    target = MagicMock(session="s-new", window="0", pane="%9", pane_pid=123)
    runtime = MagicMock()
    runtime.tmux.kill_session = AsyncMock()
    runtime.tmux.start_managed_session = AsyncMock(return_value=target)
    runtime.tmux.pipe_output = AsyncMock()
    runtime.tmux.resize_window = AsyncMock()
    runtime._find_launch_target.return_value = None
    runtime._command_for_backend.return_value = ["claude", "--resume", "thread-1"]
    runtime._record_system_event = AsyncMock()
    runtime.storage.update_session = MagicMock()
    runtime.get_session.return_value = session
    return runtime, target


def _follow(runtime: MagicMock, session: SessionRecord) -> None:
    """Apply what the plugin stores to ``session``, as the database would."""

    def apply(_: str, **updates: Any) -> None:
        for name, value in updates.items():
            setattr(session, name, value)

    runtime.storage.update_session.side_effect = apply
    runtime.update_session_fields = AsyncMock(side_effect=apply)


def _launched_model(runtime: MagicMock) -> str | None:
    args = runtime._command_for_backend.call_args.args[1]
    return args[args.index("--model") + 1] if "--model" in args else None


def _stub_lifecycle(plugin: ClaudeTtyPlugin) -> dict[str, object]:
    captured: dict[str, object] = {}

    def _fake_start_tailer(
        runtime: object,
        session_id: str,
        thread_id: str,
        cwd: str,
        *,
        start_at_end: bool = False,
        config_dir: str | None = None,
        launch_target: object = None,
        after: object = None,
        copy: Any = None,
    ) -> None:
        captured["tailer_thread_id"] = thread_id
        captured["start_at_end"] = start_at_end
        captured["tailer_config_dir"] = config_dir
        captured["tailer_launch_target"] = launch_target

    plugin._start_tailer = _fake_start_tailer  # type: ignore[method-assign]
    plugin._spawn_rate_limit_watcher = MagicMock()  # type: ignore[method-assign]
    # Default to a persisted conversation so restarts resume; the
    # before-first-turn case overrides this to False.
    plugin._conversation_exists = AsyncMock(return_value=True)  # type: ignore[method-assign]
    return captured


# ── _scrub_session_args ───────────────────────────────────────────────────────


def test_scrub_strips_managed_flags_keeps_custom() -> None:
    args = [
        "--session-id",
        "uuid-1",
        "--model",
        "opus",
        "--effort",
        "high",
        "--permission-mode",
        "plan",
        "--fork-session",
        "--verbose",
        "--add-dir",
        "/work",
    ]
    assert _scrub_session_args(args) == ["--verbose", "--add-dir", "/work"]


def test_scrub_strips_resume() -> None:
    assert _scrub_session_args(["--resume", "uuid-1", "--keep"]) == ["--keep"]


# ── _restart_with_args ────────────────────────────────────────────────────────


async def test_restart_while_running_relaunches_and_notes_interruption() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    session = _make_session(status=SessionStatus.RUNNING, model="opus")
    runtime, _ = _restart_runtime(session)

    result = await plugin._restart_with_args(runtime, session, model="sonnet")

    assert result is True
    runtime.tmux.start_managed_session.assert_awaited_once()
    note = runtime._record_system_event.call_args.args[1]
    assert "Interrupted the running turn" in note


async def test_restart_guard_raises_when_starting() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    session = _make_session(status=SessionStatus.STARTING, model="opus")
    runtime, _ = _restart_runtime(session)

    with pytest.raises(HTTPException) as exc:
        await plugin._restart_with_args(runtime, session, model="sonnet")

    assert exc.value.status_code == 400
    assert "starting" in exc.value.detail
    runtime.tmux.start_managed_session.assert_not_called()


async def test_restart_when_exited_tolerates_dead_pane_and_relaunches() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    session = _make_session(status=SessionStatus.EXITED, model="opus")
    runtime, _ = _restart_runtime(session)
    # The old pane is already gone, so killing it raises — which must be
    # swallowed so the resume relaunch still happens.
    runtime.tmux.kill_session = AsyncMock(side_effect=TmuxError("no such session"))

    result = await plugin._restart_with_args(runtime, session, model="sonnet")

    assert result is True
    runtime.tmux.start_managed_session.assert_awaited_once()
    # EXITED is not a running turn, so the note must not claim an interruption.
    note = runtime._record_system_event.call_args.args[1]
    assert "Interrupted the running turn" not in note


async def test_restart_unchanged_value_returns_false_without_relaunch() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    session = _make_session(model="opus")
    runtime, _ = _restart_runtime(session)

    result = await plugin._restart_with_args(runtime, session, model="opus")

    assert result is False
    runtime.tmux.kill_session.assert_not_called()
    runtime.tmux.start_managed_session.assert_not_called()
    runtime.storage.update_session.assert_not_called()


async def test_restart_rebuilds_resume_flags_preserving_custom_args() -> None:
    plugin = ClaudeTtyPlugin()
    captured = _stub_lifecycle(plugin)
    session = _make_session(
        model="opus",
        effort="high",
        launch_args=["--session-id", "thread-1", "--model", "opus", "--verbose"],
    )
    runtime, _ = _restart_runtime(session)

    result = await plugin._restart_with_args(runtime, session, model="sonnet")

    assert result is True
    # New value plus the untouched effort, custom arg survives, identity flag dropped.
    built_args = runtime._command_for_backend.call_args.args[1]
    assert built_args == [
        "--resume",
        "thread-1",
        "--model",
        "sonnet",
        "--effort",
        "high",
        "--verbose",
    ]
    runtime.tmux.kill_session.assert_awaited_once()
    # Stored state carries the rebuilt args and the new tmux ids.
    update_kwargs = runtime.storage.update_session.call_args.kwargs
    assert update_kwargs["status"] is SessionStatus.STARTING
    assert update_kwargs["transport_state"]["launch_args"] == built_args
    assert update_kwargs["transport_state"]["thread_id"] == "thread-1"
    # Respawn clears resolved_model; badge dims until the next reply.
    assert update_kwargs["resolved_model"] is None
    # Resumed transcript is already populated → tail from the end.
    assert captured["start_at_end"] is True


@pytest.mark.parametrize(
    "settings",
    [{"model": "opus"}, {"effort": "high"}],
    ids=["picked-again", "effort"],
)
async def test_restart_during_a_switch_goes_back_to_the_chosen_model(
    settings: dict[str, str],
) -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    session = _make_session(model="opus")
    session.fallback_model = "claude-opus-5"
    runtime, _ = _restart_runtime(session)

    result = await plugin._restart_with_args(runtime, session, **settings)

    assert result is True
    assert _launched_model(runtime) == "opus"
    assert runtime.storage.update_session.call_args.kwargs["fallback_model"] is None


async def test_restarts_before_a_reply_name_the_model_a_switch_recorded() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    session = _make_session(model=None)
    runtime, _ = _restart_runtime(session)
    _follow(runtime, session)
    runtime.storage.get_session.return_value = session
    await record_model_switch(
        runtime, session.id, ModelSwitch("claude-opus-5-6", "claude-opus-5")
    )

    for effort in ("high", "low"):
        session.status = SessionStatus.IDLE
        await plugin._restart_with_args(runtime, session, effort=effort)

        assert _launched_model(runtime) == "opus"


async def test_a_switch_recorded_during_a_restart_is_named() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    session = _make_session(model=None)
    runtime, _ = _restart_runtime(session)
    # What recording the switch writes, read while the pane is being killed.
    runtime.tmux.kill_session.side_effect = lambda *_: setattr(session, "model", "opus")

    await plugin._restart_with_args(runtime, session, effort="high")

    assert _launched_model(runtime) == "opus"


@pytest.mark.parametrize(
    "fallback", [None, "claude-opus-5"], ids=["no-fallback", "on-a-fallback"]
)
async def test_picking_the_default_names_it_until_a_reply(
    fallback: str | None,
) -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    session = _make_session(model="sonnet")
    session.fallback_model = fallback
    runtime, _ = _restart_runtime(session)
    _follow(runtime, session)

    await plugin._restart_with_args(runtime, session, model=None)
    assert _launched_model(runtime) == "default"
    session.model = None

    session.status = SessionStatus.IDLE
    await plugin._restart_with_args(runtime, session, effort="high")
    assert _launched_model(runtime) == "default"

    session.status, session.effort = SessionStatus.EXITED, "high"
    await plugin.restore_session(runtime, session)
    assert _launched_model(runtime) == "default"

    # A reply records what runs as the chosen model.
    session.status, session.model = SessionStatus.IDLE, "opus"
    await plugin._restart_with_args(runtime, session, effort="low")
    assert _launched_model(runtime) == "opus"


async def test_a_session_with_no_model_that_nobody_picked_names_none() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    session = _make_session(model=None)
    runtime, _ = _restart_runtime(session)
    _follow(runtime, session)

    await plugin._restart_with_args(runtime, session, effort="high")
    assert _launched_model(runtime) is None

    session.status = SessionStatus.EXITED
    await plugin.restore_session(runtime, session)
    assert _launched_model(runtime) is None


async def test_restore_reconstructs_custom_args_when_launch_args_absent() -> None:
    # Transport-switch handoff: the runtime resets transport_state to the neutral
    # {thread_id} (no launch_args). claude_tty restore must fall back to the
    # persisted custom args so they survive the switch, and pin the controls
    # from the session fields.
    plugin = ClaudeTtyPlugin()
    captured = _stub_lifecycle(plugin)
    now = datetime.now(UTC)
    session = SessionRecord(
        id="sess-switch",
        backend="claude_code",
        source=SessionSource.MANAGED,
        transport="claude_tty",
        title="test",
        cwd="/tmp",
        status=SessionStatus.EXITED,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/tmp/raw.log",
        structured_log_path="/tmp/structured.log",
        transport_state={"thread_id": "thread-1"},  # neutral handoff
        model="opus",
        args=["--verbose"],
    )
    runtime, _ = _restart_runtime(session)

    await plugin.restore_session(runtime, session)

    built_args = runtime._command_for_backend.call_args.args[1]
    assert built_args == ["--resume", "thread-1", "--model", "opus", "--verbose"]
    assert captured["start_at_end"] is True


async def test_reconnect_pins_controls_from_session_fields() -> None:
    # `--resume` alone falls back to the CLI default for a custom gateway model,
    # so an EXITED reconnect pins the stored controls over stale launch args.
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    session = _make_session(
        status=SessionStatus.EXITED,
        model="deepseek-v4-flash[1m]",
        effort="high",
        permission_mode="auto",
        launch_args=["--resume", "thread-1", "--verbose"],
    )
    runtime, _ = _restart_runtime(session)

    await plugin.restore_session(runtime, session)

    built_args = runtime._command_for_backend.call_args.args[1]
    assert built_args == [
        "--resume",
        "thread-1",
        "--model",
        "deepseek-v4-flash[1m]",
        "--effort",
        "high",
        "--permission-mode",
        "auto",
        "--verbose",
    ]
    state = runtime.storage.update_session.call_args.kwargs["transport_state"]
    assert state["launch_args"] == built_args


async def test_reconnect_during_a_switch_pins_the_chosen_model() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    session = _make_session(status=SessionStatus.EXITED, model="opus")
    session.fallback_model = "claude-opus-5"
    runtime, _ = _restart_runtime(session)

    await plugin.restore_session(runtime, session)

    assert _launched_model(runtime) == "opus"
    assert runtime.storage.update_session.call_args.kwargs["fallback_model"] is None


async def test_reconnect_new_thread_pins_controls() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    plugin._conversation_exists = AsyncMock(return_value=False)  # type: ignore[method-assign]
    session = _make_session(
        status=SessionStatus.EXITED,
        model="deepseek-v4-flash[1m]",
        permission_mode="auto",
    )
    runtime, _ = _restart_runtime(session)

    await plugin.restore_session(runtime, session)

    built_args = runtime._command_for_backend.call_args.args[1]
    new_thread_id = built_args[1]
    assert new_thread_id != "thread-1"
    assert built_args == [
        "--session-id",
        new_thread_id,
        "--model",
        "deepseek-v4-flash[1m]",
        "--permission-mode",
        "auto",
    ]


async def test_reconnect_in_plan_keeps_pre_plan_mode() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    session = _make_session(status=SessionStatus.EXITED, permission_mode="plan")
    session.transport_state["pre_plan_mode"] = "auto"
    runtime, _ = _restart_runtime(session)

    await plugin.restore_session(runtime, session)

    state = runtime.storage.update_session.call_args.kwargs["transport_state"]
    assert state["pre_plan_mode"] == "auto"
    assert state["launch_args"][-2:] == ["--permission-mode", "plan"]


async def test_restart_into_plan_stashes_pre_plan_mode() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    session = _make_session(permission_mode="acceptEdits")
    runtime, _ = _restart_runtime(session)

    await plugin._restart_with_args(runtime, session, permission_mode="plan")

    state = runtime.storage.update_session.call_args.kwargs["transport_state"]
    assert state["pre_plan_mode"] == "acceptEdits"


async def test_restart_leaving_plan_drops_pre_plan_mode() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    session = _make_session(permission_mode="plan")
    session.transport_state["pre_plan_mode"] = "auto"
    runtime, _ = _restart_runtime(session)

    await plugin._restart_with_args(runtime, session, permission_mode="default")

    state = runtime.storage.update_session.call_args.kwargs["transport_state"]
    assert "pre_plan_mode" not in state


async def test_restart_staying_in_plan_preserves_pre_plan_mode() -> None:
    # A model/effort swap while in plan mode must carry the stashed pre-plan mode
    # forward — new_state is rebuilt fresh, so it would otherwise be lost.
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    session = _make_session(permission_mode="plan", model="opus")
    session.transport_state["pre_plan_mode"] = "auto"
    runtime, _ = _restart_runtime(session)

    await plugin._restart_with_args(runtime, session, model="sonnet")

    state = runtime.storage.update_session.call_args.kwargs["transport_state"]
    assert state["pre_plan_mode"] == "auto"


async def test_restart_before_first_turn_uses_session_id_not_resume() -> None:
    # A settings change made before the first message has no persisted thread to
    # resume; relaunching with --resume would make the CLI exit with "no
    # conversation found" and kill the pane. The relaunch must reuse the same
    # thread id via --session-id instead.
    plugin = ClaudeTtyPlugin()
    captured = _stub_lifecycle(plugin)
    plugin._conversation_exists = AsyncMock(return_value=False)  # type: ignore[method-assign]
    session = _make_session(
        permission_mode="auto",
        launch_args=["--session-id", "thread-1", "--permission-mode", "auto"],
    )
    runtime, _ = _restart_runtime(session)

    result = await plugin._restart_with_args(runtime, session, permission_mode="plan")

    assert result is True
    built_args = runtime._command_for_backend.call_args.args[1]
    assert built_args[:2] == ["--session-id", "thread-1"]
    assert "--resume" not in built_args
    assert "--permission-mode" in built_args and "plan" in built_args
    # A never-written transcript is read from the start, not tailed from the end.
    assert captured["start_at_end"] is False


async def test_restart_clears_pending_approval_and_tailer() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    plugin._pending_approvals["sess-1"] = MagicMock()
    session = _make_session(model="opus")
    runtime, _ = _restart_runtime(session)

    await plugin._restart_with_args(runtime, session, model="sonnet")

    assert "sess-1" not in plugin._pending_approvals


# ── _launch_resumed_pane (fork promotion) ─────────────────────────────────────


async def test_launch_resumed_pane_kills_pane_on_post_start_failure() -> None:
    """A failure after the pane is started must kill it, so fork_aside's rollback
    doesn't leave an unmanaged claude process holding the fork thread."""
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    parent = _make_session(session_id="parent-1")
    new_session = _make_session(session_id="new-1", thread_id=None)
    runtime, target = _restart_runtime(new_session)
    # A step after start_managed_session raises.
    runtime.tmux.pipe_output = AsyncMock(side_effect=TmuxError("pipe failed"))

    with pytest.raises(TmuxError):
        await plugin._launch_resumed_pane(runtime, parent, new_session, "fork-thread")

    runtime.tmux.start_managed_session.assert_awaited_once()
    runtime.tmux.kill_session.assert_awaited_once_with(target.session)


async def test_launch_resumed_pane_names_a_default_the_parent_picked() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    parent = _make_session(
        session_id="parent-1",
        launch_args=["--resume", "thread-1", "--model", "default"],
    )
    new_session = _make_session(session_id="new-1", thread_id=None)
    runtime, _ = _restart_runtime(new_session)

    await plugin._launch_resumed_pane(runtime, parent, new_session, "fork-thread")

    assert _launched_model(runtime) == "default"


async def test_launch_resumed_pane_pins_controls_from_new_session() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    parent = _make_session(
        session_id="parent-1",
        permission_mode="plan",
        launch_args=["--resume", "thread-1", "--model", "stale", "--verbose"],
    )
    parent.transport_state["pre_plan_mode"] = "auto"
    new_session = _make_session(
        session_id="new-1",
        thread_id=None,
        model="deepseek-v4-flash[1m]",
        effort="high",
        permission_mode="plan",
    )
    runtime, _ = _restart_runtime(new_session)

    await plugin._launch_resumed_pane(runtime, parent, new_session, "fork-thread")

    built_args = runtime._command_for_backend.call_args.args[1]
    assert built_args == [
        "--resume",
        "fork-thread",
        "--model",
        "deepseek-v4-flash[1m]",
        "--effort",
        "high",
        "--permission-mode",
        "plan",
        "--verbose",
    ]
    state = runtime.storage.update_session.call_args.kwargs["transport_state"]
    assert state["launch_args"] == built_args
    assert state["pre_plan_mode"] == "auto"
    # The folder exists, so nothing is said about it.
    notes = [call.args[1] for call in runtime._record_system_event.call_args_list]
    assert not any("no longer exists" in note for note in notes)


# ── apply_effort return contract ──────────────────────────────────────────────


async def test_apply_effort_returns_true_on_change() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    session = _make_session(effort="low")
    runtime, _ = _restart_runtime(session)

    assert await plugin.apply_effort(runtime, session, "high") is True


async def test_apply_effort_returns_false_when_unchanged() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    session = _make_session(effort="high")
    runtime, _ = _restart_runtime(session)

    assert await plugin.apply_effort(runtime, session, "high") is False
    runtime.tmux.start_managed_session.assert_not_called()


# ── custom CLI args validation ────────────────────────────────────────────────


def test_validate_custom_args_rejects_reserved() -> None:
    for arg in ("--model=opus", "--resume", "--session-id", "--permission-mode"):
        with pytest.raises(HTTPException) as exc:
            _validate_custom_args([arg])
        assert exc.value.status_code == 400


def test_validate_custom_args_allows_passthrough() -> None:
    _validate_custom_args(["--verbose", "--add-dir", "/work"])


async def test_create_session_rejects_reserved_flags() -> None:
    plugin = ClaudeTtyPlugin()
    runtime = MagicMock()
    request = SessionCreateRequest(
        backend="claude_tty", cwd="/tmp", args=["--model", "opus"]
    )

    with pytest.raises(HTTPException) as exc:
        await plugin.create_session(
            runtime,
            request,
            session_id="sess-1",
            launch_target=None,
            title="t",
            raw_log=Path("/tmp/raw.log"),
            structured_log=Path("/tmp/events.jsonl"),
            git_meta=MagicMock(repo_name=None, branch=None),
            permission_mode=None,
            resolved_model=None,
            resolved_effort=None,
        )

    assert exc.value.status_code == 400
    # Bailed before touching tmux.
    runtime.tmux.start_managed_session.assert_not_called()


def _launch_runtime() -> tuple[MagicMock, dict[str, SessionRecord]]:
    """A runtime that records whatever SessionRecord the plugin persists."""
    target = MagicMock(session="s-1", window="0", pane="%0", pane_pid=99)
    runtime = MagicMock()
    runtime.registry = build_default_registry()
    runtime.tmux.start_managed_session = AsyncMock(return_value=target)
    runtime.tmux.pipe_output = AsyncMock()
    runtime.tmux.resize_window = AsyncMock()
    runtime._find_launch_target.return_value = None
    runtime._command_for_backend.return_value = ["claude"]
    runtime._record_system_event = AsyncMock()
    runtime.clone_transcript = AsyncMock()
    runtime.record_fork_note = AsyncMock()
    created: dict[str, SessionRecord] = {}

    def _store(record: SessionRecord) -> None:
        created["record"] = record

    runtime.storage.create_session = MagicMock(side_effect=_store)
    runtime.get_session = MagicMock(side_effect=lambda _sid: created["record"])
    return runtime, created


@pytest.mark.asyncio
async def test_create_session_records_requested_agent_backend() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    runtime, created = _launch_runtime()

    session = await plugin.create_session(
        runtime,
        SessionCreateRequest(backend="claude_code", cwd="/tmp", args=[]),
        session_id="sess-1",
        launch_target=None,
        title="t",
        raw_log=Path("/tmp/raw.log"),
        structured_log=Path("/tmp/events.jsonl"),
        git_meta=MagicMock(repo_name=None, branch=None),
        permission_mode=None,
        resolved_model=None,
        resolved_effort=None,
    )

    # The (agent, transport) pair is recorded as claude_code + claude_tty even
    # though the claude_tty driver built and launched the TUI command.
    assert session.backend == "claude_code"
    assert session.transport == "claude_tty"
    assert created["record"].backend == "claude_code"
    assert runtime._command_for_backend.call_args.args[0] == "claude_tty"


@pytest.mark.asyncio
async def test_create_session_legacy_claude_tty_backend_unchanged() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    runtime, _ = _launch_runtime()

    session = await plugin.create_session(
        runtime,
        SessionCreateRequest(backend="claude_tty", cwd="/tmp", args=[]),
        session_id="sess-1",
        launch_target=None,
        title="t",
        raw_log=Path("/tmp/raw.log"),
        structured_log=Path("/tmp/events.jsonl"),
        git_meta=MagicMock(repo_name=None, branch=None),
        permission_mode=None,
        resolved_model=None,
        resolved_effort=None,
    )

    assert session.backend == "claude_tty"
    assert session.transport == "claude_tty"


@pytest.mark.asyncio
async def test_fork_session_inherits_source_agent_backend() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    runtime, created = _launch_runtime()
    source = _make_session(
        session_id="src",
        thread_id="thread-src",
        launch_env={"SECRET_TOKEN": "sk-tty", "CLAUDE_CONFIG_DIR": "/cfg"},
    )
    source.backend = "claude_code"
    source.model = None
    source.transport_state["launch_args"] = ["--model", "default"]

    forked = await plugin.fork_session(
        runtime,
        source,
        new_session_id="fork-1",
        title="forked",
        raw_log=Path("/tmp/raw.log"),
        structured_log=Path("/tmp/events.jsonl"),
    )

    assert forked.backend == "claude_code"
    assert forked.transport == "claude_tty"
    assert _launched_model(runtime) == "default"
    assert created["record"].backend == "claude_code"
    # The child persists the source's private launch env, and the resumed tmux
    # command is built with that same environment (secret included).
    assert created["record"].launch_env == {
        "SECRET_TOKEN": "sk-tty",
        "CLAUDE_CONFIG_DIR": "/cfg",
    }
    assert (
        runtime._command_for_backend.call_args.kwargs["launch_env"] == source.launch_env
    )


@pytest.mark.asyncio
async def test_fork_session_materializes_transcript_and_seeds_events(
    tmp_path: Path,
) -> None:
    plugin = ClaudeTtyPlugin()
    captured = _stub_lifecycle(plugin)
    runtime, created = _launch_runtime()
    cwd = str(tmp_path / "work")
    config_dir = str(tmp_path / "cfg")
    source = _make_session(
        session_id="src",
        thread_id="thread-src",
        model="deepseek-v4-flash[1m]",
        effort="high",
        launch_env={"CLAUDE_CONFIG_DIR": config_dir},
    )
    source.cwd = cwd
    # Give the parent a real transcript so the fork can be materialized.
    src_path = transcript_path(cwd, "thread-src", config_dir)
    src_path.parent.mkdir(parents=True, exist_ok=True)
    src_path.write_text('{"type":"user","sessionId":"thread-src"}\n')

    forked = await plugin.fork_session(
        runtime,
        source,
        new_session_id="fork-1",
        title="forked",
        raw_log=tmp_path / "raw.log",
        structured_log=tmp_path / "events.jsonl",
    )

    new_thread_id = forked.transport_state["thread_id"]
    # The parent transcript is copied under the new thread id.
    dst_path = transcript_path(cwd, new_thread_id, config_dir)
    assert dst_path.exists()
    assert dst_path.read_text() == src_path.read_text()
    # A materialized fork resumes the copy and tails from its end; the seeded
    # history reaches the DB through clone_transcript, not the tailer.
    built_args = runtime._command_for_backend.call_args.args[1]
    assert built_args == [
        "--resume",
        new_thread_id,
        "--model",
        "deepseek-v4-flash[1m]",
        "--effort",
        "high",
    ]
    assert captured["start_at_end"] is True
    runtime.clone_transcript.assert_awaited_once_with("src", "fork-1", None)


@pytest.mark.asyncio
async def test_fork_session_falls_back_to_native_fork_without_transcript() -> None:
    plugin = ClaudeTtyPlugin()
    captured = _stub_lifecycle(plugin)
    runtime, _ = _launch_runtime()
    # No transcript on disk, so materialization fails and the fork uses the
    # native lazy path.
    source = _make_session(
        session_id="src",
        thread_id="thread-src",
        model="deepseek-v4-flash[1m]",
        permission_mode="plan",
    )
    source.transport_state["pre_plan_mode"] = "auto"

    forked = await plugin.fork_session(
        runtime,
        source,
        new_session_id="fork-1",
        title="forked",
        raw_log=Path("/tmp/raw.log"),
        structured_log=Path("/tmp/events.jsonl"),
    )

    new_thread_id = forked.transport_state["thread_id"]
    built_args = runtime._command_for_backend.call_args.args[1]
    assert built_args == [
        "--resume",
        "thread-src",
        "--fork-session",
        "--session-id",
        new_thread_id,
        "--model",
        "deepseek-v4-flash[1m]",
        "--permission-mode",
        "plan",
    ]
    assert forked.transport_state["pre_plan_mode"] == "auto"
    assert captured["start_at_end"] is False
    runtime.clone_transcript.assert_not_awaited()


def _cut_fork_source(tmp_path: Path) -> tuple[SessionRecord, Path, str]:
    """A source whose transcript holds two turns, and the first turn's end."""
    config_dir = str(tmp_path / "cfg")
    source = _make_session(
        session_id="src",
        thread_id="thread-src",
        launch_env={"CLAUDE_CONFIG_DIR": config_dir},
    )
    source.cwd = str(tmp_path / "work")
    path = transcript_path(source.cwd, "thread-src", config_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    first = '{"type":"user","sessionId":"thread-src","uuid":"u1"}\n'
    path.write_text(first + '{"type":"user","sessionId":"thread-src","uuid":"u2"}\n')
    return source, path, first


async def _cut_fork(
    plugin: ClaudeTtyPlugin,
    runtime: MagicMock,
    source: SessionRecord,
    length: int,
) -> tuple[SessionRecord, ForkPlan]:
    plan = ForkPlan(kind="through", sequences=frozenset({1}), cut=ClaudeCut(length))
    forked = await plugin.fork_session(
        runtime,
        source,
        new_session_id="fork-1",
        title="forked",
        raw_log=Path("/tmp/raw.log"),
        structured_log=Path("/tmp/events.jsonl"),
        plan=plan,
    )
    return forked, plan


@pytest.mark.asyncio
async def test_a_cut_fork_resumes_a_copy_that_ends_at_the_cut(tmp_path: Path) -> None:
    plugin = ClaudeTtyPlugin()
    captured = _stub_lifecycle(plugin)
    runtime, _ = _launch_runtime()
    source, path, first = _cut_fork_source(tmp_path)
    before = path.read_bytes()

    forked, plan = await _cut_fork(plugin, runtime, source, len(first))

    thread_id = forked.transport_state["thread_id"]
    assert path.with_name(f"{thread_id}.jsonl").read_text() == first
    assert path.read_bytes() == before
    built_args = runtime._command_for_backend.call_args.args[1]
    assert built_args[:2] == ["--resume", thread_id]
    assert "--fork-session" not in built_args
    assert captured["start_at_end"] is True
    runtime.clone_transcript.assert_awaited_once_with("src", "fork-1", plan)


@pytest.mark.asyncio
async def test_a_cut_fork_that_fails_leaves_no_copy_or_pane(tmp_path: Path) -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    plugin._cancel_tailer = AsyncMock()  # type: ignore[method-assign]
    runtime, _ = _launch_runtime()
    runtime.tmux.kill_session = AsyncMock()
    runtime.record_fork_note = AsyncMock(side_effect=RuntimeError("boom"))
    source, path, first = _cut_fork_source(tmp_path)

    with pytest.raises(RuntimeError):
        await _cut_fork(plugin, runtime, source, len(first))

    assert [p.name for p in path.parent.iterdir()] == [path.name]
    runtime.tmux.kill_session.assert_awaited_once_with("fork-1")
    plugin._cancel_tailer.assert_awaited_once_with("fork-1")


@pytest.mark.parametrize("plan", [None, ForkPlan(kind="summary")])
@pytest.mark.asyncio
async def test_a_whole_fork_that_fails_leaves_no_copy(
    tmp_path: Path, plan: ForkPlan | None
) -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    plugin._cancel_tailer = AsyncMock()  # type: ignore[method-assign]
    runtime, _ = _launch_runtime()
    runtime.tmux.kill_session = AsyncMock()
    runtime.record_fork_note = AsyncMock(side_effect=RuntimeError("boom"))
    source, path, _ = _cut_fork_source(tmp_path)
    before = path.read_bytes()

    with pytest.raises(RuntimeError):
        await plugin.fork_session(
            runtime,
            source,
            new_session_id="fork-1",
            title="forked",
            raw_log=Path("/tmp/raw.log"),
            structured_log=Path("/tmp/events.jsonl"),
            plan=plan,
        )

    assert [p.name for p in path.parent.iterdir()] == [path.name]
    assert path.read_bytes() == before


@pytest.mark.asyncio
async def test_a_cut_fork_is_never_made_whole_instead(tmp_path: Path) -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    runtime, _ = _launch_runtime()
    source, path, first = _cut_fork_source(tmp_path)
    path.unlink()

    with pytest.raises(HTTPException) as excinfo:
        await _cut_fork(plugin, runtime, source, len(first))

    assert excinfo.value.status_code == 409
    runtime.tmux.start_managed_session.assert_not_awaited()


# ── list_threads dedup ────────────────────────────────────────────────────────


def _thread_info(thread_id: str) -> ClaudeThreadInfo:
    now = datetime.now(UTC)
    return ClaudeThreadInfo(
        id=thread_id,
        cwd="/work",
        title=f"thread {thread_id}",
        branch=None,
        repo_name="work",
        preview="hello",
        created_at=now,
        updated_at=now,
    )


async def test_list_threads_dedups_imported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        plugin_mod,
        "list_local_claude_threads",
        lambda config_dir=None: [_thread_info("t-a"), _thread_info("t-b")],
    )
    plugin = ClaudeTtyPlugin()
    runtime = MagicMock()
    runtime.discovery_env = AsyncMock(return_value={})
    runtime.storage.list_sessions.return_value = [
        _make_session(session_id="s1", thread_id="t-a"),
    ]

    summaries = await plugin.list_threads(runtime)

    assert [s.id for s in summaries] == ["t-b"]


# ── command completions ───────────────────────────────────────────────────────


async def test_list_command_completions_surfaces_compact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Isolate the static built-ins from on-disk skill/command discovery.
    monkeypatch.setattr(
        plugin_mod, "list_claude_command_completions", AsyncMock(return_value=[])
    )
    plugin = ClaudeTtyPlugin()
    runtime = MagicMock()
    runtime._find_launch_target.return_value = None
    session = _make_session()

    completions = await plugin.list_command_completions(runtime, session)

    compact = next(c for c in completions if c.name == "compact")
    assert compact.replacement == "/compact "
    assert compact.dispatch == "plain_text"


async def test_list_command_completions_merges_dynamic_skills(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    skill = CommandCompletion(
        id="claude:skill:deep-research",
        trigger="/",
        replacement="/deep-research ",
        name="deep-research",
        description="Run deep research",
        kind="skill",
        source="user_skill",
        dispatch="plain_text",
    )
    monkeypatch.setattr(
        plugin_mod,
        "list_claude_command_completions",
        AsyncMock(return_value=[skill]),
    )
    plugin = ClaudeTtyPlugin()
    runtime = MagicMock()
    runtime._find_launch_target.return_value = None
    session = _make_session()

    names = {c.name for c in await plugin.list_command_completions(runtime, session)}

    assert {"compact", "deep-research"} <= names


async def test_list_threads_remote_returns_empty() -> None:
    plugin = ClaudeTtyPlugin()
    runtime = MagicMock()

    assert await plugin.list_threads(runtime, launch_target_id="remote") == []


# ── import_thread ─────────────────────────────────────────────────────────────


async def test_import_thread_resumes_and_starts_tailer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    info = _thread_info("imp-1")
    info.cwd = str(tmp_path)
    monkeypatch.setattr(
        plugin_mod, "find_local_claude_thread", lambda thread_id, config_dir=None: info
    )
    plugin = ClaudeTtyPlugin()
    captured = _stub_lifecycle(plugin)

    target = MagicMock(session="s", window="0", pane="%1", pane_pid=7)
    runtime = MagicMock()
    runtime._generate_session_id.return_value = "claude_tty-abcd"
    runtime._session_dir.return_value = tmp_path
    runtime._command_for_backend.return_value = ["claude", "--resume", "imp-1"]
    runtime.tmux.start_managed_session = AsyncMock(return_value=target)
    runtime.tmux.pipe_output = AsyncMock()
    runtime.tmux.resize_window = AsyncMock()
    runtime.storage.list_sessions.return_value = []
    runtime.storage.create_session = MagicMock()
    runtime._record_system_event = AsyncMock()
    runtime.seed_thread_history = AsyncMock(return_value=0)
    created_holder: dict[str, SessionRecord] = {}

    def _create(session: SessionRecord) -> None:
        created_holder["session"] = session

    runtime.storage.create_session.side_effect = _create
    runtime.get_session.side_effect = lambda sid: created_holder["session"]

    request = ClaudeThreadImportRequest(thread_id="imp-1")
    result = await plugin.import_thread(runtime, request)

    assert result.transport_state["thread_id"] == "imp-1"
    # The effective model (configured default here) is pinned on the resume
    # command and persisted so the context-window denominator is deterministic.
    assert result.transport_state["launch_args"] == [
        "--resume",
        "imp-1",
        "--model",
        "opus",
    ]
    assert result.model == "opus"
    assert result.backend == "claude_tty"
    # Resume tails from the end of the already-populated transcript.
    assert captured["tailer_thread_id"] == "imp-1"
    assert captured["start_at_end"] is True
    # Resumed thread import recorded with provenance metadata.
    meta = runtime._record_system_event.call_args.kwargs["metadata"]
    assert meta["imported_thread_id"] == "imp-1"


async def test_import_thread_seeds_token_usage_ledger_from_transcript(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The resumed pane's tailer starts at EOF (asserted above), so the
    # on-disk transcript read here is the only source of per-turn model for
    # the imported turns' ledger.
    thread_id = "44444444-4444-4444-4444-444444444444"
    claude_config_dir = tmp_path / "claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude_config_dir))
    project_dir = claude_config_dir / "projects" / "-work"
    project_dir.mkdir(parents=True)
    transcript = project_dir / f"{thread_id}.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "id": "msg_1",
                    "model": "claude-sonnet-4-5",
                    "content": [{"type": "text", "text": "hi"}],
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    info = _thread_info(thread_id)
    info.cwd = str(tmp_path)
    monkeypatch.setattr(
        plugin_mod, "find_local_claude_thread", lambda tid, config_dir=None: info
    )
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)

    target = MagicMock(session="s", window="0", pane="%1", pane_pid=7)
    runtime = MagicMock()
    runtime._generate_session_id.return_value = "claude_tty-token"
    runtime._session_dir.return_value = tmp_path
    runtime._command_for_backend.return_value = ["claude", "--resume", thread_id]
    runtime.tmux.start_managed_session = AsyncMock(return_value=target)
    runtime.tmux.pipe_output = AsyncMock()
    runtime.tmux.resize_window = AsyncMock()
    runtime.storage.list_sessions.return_value = []
    created_holder: dict[str, SessionRecord] = {}
    runtime.storage.create_session.side_effect = lambda s: created_holder.update(
        session=s
    )
    runtime.get_session.side_effect = lambda sid: created_holder["session"]
    runtime._record_system_event = AsyncMock()
    runtime.seed_thread_history = AsyncMock(return_value=0)
    runtime.publish_token_usage_record = AsyncMock()

    request = ClaudeThreadImportRequest(thread_id=thread_id)
    await plugin.import_thread(runtime, request)

    runtime.publish_token_usage_record.assert_called_once()
    session_id, record = runtime.publish_token_usage_record.call_args.args
    assert session_id == "claude_tty-token"
    assert record.record_id == "msg_1"
    assert record.model == "claude-sonnet-4-5"
    assert runtime.publish_token_usage_record.call_args.kwargs == {"publish": False}


async def test_import_thread_persists_resolving_agent_backend(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # When the runtime resolves claude_code's emulated transport to this driver,
    # the imported session is persisted under the agent (claude_code), not the
    # driver's own id, while the transport stays claude_tty.
    info = _thread_info("imp-2")
    info.cwd = str(tmp_path)
    monkeypatch.setattr(
        plugin_mod, "find_local_claude_thread", lambda thread_id, config_dir=None: info
    )
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)

    target = MagicMock(session="s", window="0", pane="%1", pane_pid=7)
    runtime = MagicMock()
    runtime._generate_session_id.return_value = "claude_tty-efgh"
    runtime._session_dir.return_value = tmp_path
    runtime._command_for_backend.return_value = ["claude", "--resume", "imp-2"]
    runtime.tmux.start_managed_session = AsyncMock(return_value=target)
    runtime.tmux.pipe_output = AsyncMock()
    runtime.tmux.resize_window = AsyncMock()
    runtime.storage.list_sessions.return_value = []
    created_holder: dict[str, SessionRecord] = {}
    runtime.storage.create_session.side_effect = lambda s: created_holder.update(
        session=s
    )
    runtime.get_session.side_effect = lambda sid: created_holder["session"]
    runtime._record_system_event = AsyncMock()
    runtime.seed_thread_history = AsyncMock(return_value=0)

    request = ClaudeThreadImportRequest(thread_id="imp-2")
    result = await plugin.import_thread(runtime, request, agent="claude_code")

    assert result.backend == "claude_code"
    assert result.transport == "claude_tty"
    assert result.transport_state["thread_id"] == "imp-2"


async def test_import_thread_refuses_a_missing_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    info = _thread_info("imp-gone")
    info.cwd = str(tmp_path / "gone")
    monkeypatch.setattr(
        plugin_mod, "find_local_claude_thread", lambda thread_id, config_dir=None: info
    )
    runtime = MagicMock()
    runtime._require_pane_folder = SessionRuntime._require_pane_folder

    with pytest.raises(HTTPException, match="working folder does not exist"):
        await ClaudeTtyPlugin().import_thread(
            runtime, ClaudeThreadImportRequest(thread_id="imp-gone")
        )

    runtime.tmux.start_managed_session.assert_not_called()


async def test_import_thread_missing_raises_404(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        plugin_mod, "find_local_claude_thread", lambda thread_id, config_dir=None: None
    )
    plugin = ClaudeTtyPlugin()
    runtime = MagicMock()

    with pytest.raises(HTTPException) as exc:
        await plugin.import_thread(runtime, ClaudeThreadImportRequest(thread_id="gone"))

    assert exc.value.status_code == 404


async def test_import_thread_already_imported_raises_400(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    info = _thread_info("dup-1")
    info.cwd = str(tmp_path)
    monkeypatch.setattr(
        plugin_mod, "find_local_claude_thread", lambda thread_id, config_dir=None: info
    )
    plugin = ClaudeTtyPlugin()
    runtime = MagicMock()
    runtime.storage.list_sessions.return_value = [
        _make_session(session_id="s1", thread_id="dup-1"),
    ]

    with pytest.raises(HTTPException) as exc:
        await plugin.import_thread(
            runtime, ClaudeThreadImportRequest(thread_id="dup-1")
        )

    assert exc.value.status_code == 400


async def test_import_thread_remote_not_supported() -> None:
    plugin = ClaudeTtyPlugin()
    runtime = MagicMock()

    with pytest.raises(HTTPException) as exc:
        await plugin.import_thread(
            runtime,
            ClaudeThreadImportRequest(thread_id="x", launch_target_id="remote"),
        )

    assert exc.value.status_code == 400


@pytest.mark.parametrize("path", ["restart", "reconnect"])
async def test_a_relaunch_records_the_hook_its_new_pane_loads(path: str) -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    plugin._pane_command = AsyncMock(  # type: ignore[method-assign]
        return_value=_PaneLaunch(["claude"], "/hooks/new")
    )
    status = SessionStatus.EXITED if path == "reconnect" else SessionStatus.IDLE
    session = _make_session(status=status, model="opus")
    session.transport_state[HOOK_STATE_KEY] = "/hooks/old"
    runtime, _ = _restart_runtime(session)

    if path == "reconnect":
        await plugin.restore_session(runtime, session)
    else:
        await plugin._restart_with_args(runtime, session, model="sonnet")

    state = runtime.storage.update_session.call_args.kwargs["transport_state"]
    assert state[HOOK_STATE_KEY] == "/hooks/new"


@pytest.mark.asyncio
async def test_create_session_kills_a_pane_that_got_no_record() -> None:
    plugin = ClaudeTtyPlugin()
    _stub_lifecycle(plugin)
    runtime, created = _launch_runtime()
    runtime.tmux.kill_session = AsyncMock()
    runtime.tmux.pipe_output = AsyncMock(side_effect=TmuxError("pipe failed"))

    with pytest.raises(HTTPException) as exc:
        await plugin.create_session(
            runtime,
            SessionCreateRequest(backend="claude_tty", cwd="/tmp", args=[]),
            session_id="sess-1",
            launch_target=None,
            title="t",
            raw_log=Path("/tmp/raw.log"),
            structured_log=Path("/tmp/events.jsonl"),
            git_meta=MagicMock(repo_name=None, branch=None),
            permission_mode=None,
            resolved_model=None,
            resolved_effort=None,
        )

    assert exc.value.status_code == 400
    assert not created
    runtime.tmux.kill_session.assert_awaited_once_with("sess-1")
