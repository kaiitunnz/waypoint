"""Claude is launched with the account-dialog opt-out on every path that starts it
on an existing thread, and a session's launch env can still turn it back on."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from waypoint.backends.claude_code.plugin import ClaudeCodePlugin
from waypoint.backends.claude_code.schemas import ClaudeThreadImportRequest
from waypoint.backends.claude_code.threads import ClaudeThreadInfo
from waypoint.backends.claude_tty import plugin as tty_mod
from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.runtime import SessionRuntime, _default_env
from waypoint.schemas import (
    SessionCreateRequest,
    SessionRecord,
    SessionSource,
    SessionStatus,
)
from waypoint.settings import Settings
from waypoint.storage import Storage

OPT_OUT = "CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG"
TOKEN_ENV = {"ANTHROPIC_AUTH_TOKEN": "not-a-token", "ANTHROPIC_BASE_URL": "http://x"}


def _real_runtime(tmp_path: Path) -> SessionRuntime:
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    return SessionRuntime(settings, Storage(settings.database_path))


def _ssh_target() -> SshLaunchTargetConfig:
    return SshLaunchTargetConfig(id="box", name="Box", ssh_destination="me@example.com")


def _session(
    *,
    status: SessionStatus = SessionStatus.EXITED,
    launch_env: dict[str, str] | None = None,
) -> SessionRecord:
    now = datetime.now(UTC)
    return SessionRecord(
        id="sess-1",
        backend="claude_code",
        source=SessionSource.MANAGED,
        transport="claude_tty",
        title="t",
        cwd="/tmp",
        status=status,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/tmp/raw.log",
        structured_log_path="/tmp/events.jsonl",
        transport_state={
            "thread_id": "thread-1",
            "tmux_session": "sess-1",
            "tmux_window": "0",
            "tmux_pane": "%0",
            "launch_args": ["--resume", "thread-1"],
        },
        launch_env=launch_env or {},
    )


def _tty_runtime(tmp_path: Path) -> tuple[MagicMock, list[list[str]]]:
    """A mocked runtime whose launch command is built by a real one."""
    real = _real_runtime(tmp_path)
    commands: list[list[str]] = []

    def build(*args: Any, **kwargs: Any) -> list[str]:
        command = real._command_for_backend(*args, **kwargs)
        commands.append(command)
        return command

    target = MagicMock(session="s-new", window="0", pane="%9", pane_pid=123)
    runtime = MagicMock()
    runtime._command_for_backend.side_effect = build
    runtime._find_launch_target.return_value = None
    runtime.tmux.kill_session = AsyncMock()
    runtime.tmux.start_managed_session = AsyncMock(return_value=target)
    runtime.tmux.pipe_output = AsyncMock()
    runtime.tmux.resize_window = AsyncMock()
    runtime._record_system_event = AsyncMock()
    runtime.storage.list_sessions.return_value = []
    runtime.drop_pending_approval = AsyncMock()
    return runtime, commands


def _stub(plugin: ClaudeTtyPlugin) -> None:
    plugin._start_tailer = MagicMock()  # type: ignore[method-assign]
    plugin._spawn_rate_limit_watcher = MagicMock()  # type: ignore[method-assign]
    plugin._cancel_tailer = AsyncMock()  # type: ignore[method-assign]
    plugin.drop_pending_approval = AsyncMock()  # type: ignore[method-assign]
    plugin._conversation_exists = AsyncMock(return_value=True)  # type: ignore[method-assign]


def _opted_out(command: list[str]) -> bool:
    return f"{OPT_OUT}=1" in command


# ── the env funnels ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("backend", ["claude_code", "claude_tty"])
def test_claude_process_env_opts_out_of_the_account_dialog(
    tmp_path: Path, backend: str
) -> None:
    runtime = _real_runtime(tmp_path)

    env = runtime._agent_process_env(backend, dict(TOKEN_ENV), session_id="s1")

    assert env[OPT_OUT] == "1"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "not-a-token"
    assert env["CLAUDE_CODE_NO_FLICKER"] == "1"


@pytest.mark.parametrize("backend", ["codex", "opencode", "tmux"])
def test_other_agents_get_no_claude_default(tmp_path: Path, backend: str) -> None:
    runtime = _real_runtime(tmp_path)

    assert OPT_OUT not in runtime._agent_process_env(backend, {})
    assert OPT_OUT not in runtime.account_lookup_env(backend, {})


def test_launch_env_overrides_the_opt_out_but_not_required_env(
    tmp_path: Path,
) -> None:
    runtime = _real_runtime(tmp_path)

    env = runtime._agent_process_env(
        "claude_tty", {OPT_OUT: "0", "CLAUDE_CODE_NO_FLICKER": "0"}
    )

    assert env[OPT_OUT] == "0"
    assert env["CLAUDE_CODE_NO_FLICKER"] == "1"


def test_account_lookup_env_carries_the_opt_out_locally_and_remotely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(OPT_OUT, raising=False)
    runtime = _real_runtime(tmp_path)

    assert runtime.account_lookup_env("claude_code", {})[OPT_OUT] == "1"
    remote = runtime.account_lookup_env("claude_code", {}, launch_target=_ssh_target())
    assert remote[OPT_OUT] == "1"
    overridden = runtime.account_lookup_env("claude_code", {OPT_OUT: "0"})
    assert overridden[OPT_OUT] == "0"


def test_a_plugin_without_a_default_env_still_registers_and_launches(
    tmp_path: Path,
) -> None:
    # Plugins written before ``default_env`` have only ``extra_env``.
    class Older:
        extra_env = {"KEEP": "1"}

    assert _default_env(Older()) == {}  # type: ignore[arg-type]
    assert _default_env(ClaudeCodePlugin()) == {OPT_OUT: "1"}


def test_a_backend_environment_value_does_not_beat_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Waypoint's own default decides, not whatever the backend process inherited.
    monkeypatch.setenv(OPT_OUT, "0")
    runtime = _real_runtime(tmp_path)

    assert runtime.account_lookup_env("claude_code", {})[OPT_OUT] == "1"


def test_tmux_command_carries_the_opt_out_local_and_remote(tmp_path: Path) -> None:
    runtime = _real_runtime(tmp_path)

    local = runtime._command_for_backend(
        "claude_tty", ["--resume", "t"], launch_env=dict(TOKEN_ENV)
    )
    assert local[0] == "env" and _opted_out(local)

    remote = runtime._command_for_backend(
        "claude_tty",
        ["--resume", "t"],
        launch_target=_ssh_target(),
        cwd="~/work",
        allocate_tty=True,
        launch_env=dict(TOKEN_ENV),
    )
    assert f"{OPT_OUT}=1" in remote[-1]

    off = runtime._command_for_backend(
        "claude_tty", ["--resume", "t"], launch_env={OPT_OUT: "0"}
    )
    assert f"{OPT_OUT}=0" in off and not _opted_out(off)


# ── every claude_tty path that starts claude on a thread ──────────────────────


async def test_tty_create_session_opts_out(tmp_path: Path) -> None:
    plugin = ClaudeTtyPlugin()
    _stub(plugin)
    runtime, commands = _tty_runtime(tmp_path)
    runtime.get_session.side_effect = lambda _id: _session()

    await plugin.create_session(
        runtime,
        SessionCreateRequest(
            backend="claude_code", cwd="/tmp", args=[], launch_env=dict(TOKEN_ENV)
        ),
        session_id="sess-1",
        launch_target=None,
        title="t",
        raw_log=tmp_path / "raw.log",
        structured_log=tmp_path / "events.jsonl",
        git_meta=MagicMock(repo_name=None, branch=None),
        permission_mode=None,
        resolved_model=None,
        resolved_effort=None,
    )

    assert _opted_out(commands[-1])


async def test_tty_reattach_opts_out(tmp_path: Path) -> None:
    plugin = ClaudeTtyPlugin()
    _stub(plugin)
    runtime, commands = _tty_runtime(tmp_path)
    session = _session(launch_env=dict(TOKEN_ENV))
    runtime.get_session.return_value = session

    await plugin.restore_session(runtime, session)

    assert "--resume" in commands[-1] and _opted_out(commands[-1])


async def test_tty_control_swap_opts_out(tmp_path: Path) -> None:
    plugin = ClaudeTtyPlugin()
    _stub(plugin)
    runtime, commands = _tty_runtime(tmp_path)
    session = _session(status=SessionStatus.IDLE, launch_env=dict(TOKEN_ENV))
    runtime.get_session.return_value = session

    await plugin.apply_model(runtime, session, model="opus")

    assert _opted_out(commands[-1])


async def test_tty_fork_opts_out(tmp_path: Path) -> None:
    plugin = ClaudeTtyPlugin()
    _stub(plugin)
    plugin._materialize_forked_transcript = AsyncMock(return_value=False)  # type: ignore[method-assign]
    runtime, commands = _tty_runtime(tmp_path)
    source = _session(status=SessionStatus.IDLE, launch_env=dict(TOKEN_ENV))
    runtime.get_session.side_effect = lambda _id: source
    runtime.storage.create_session = MagicMock()

    await plugin.fork_session(
        runtime,
        source,
        new_session_id="fork-1",
        title="f",
        raw_log=tmp_path / "raw.log",
        structured_log=tmp_path / "events.jsonl",
    )

    assert "--fork-session" in commands[-1] and _opted_out(commands[-1])


async def test_tty_side_question_promotion_opts_out(tmp_path: Path) -> None:
    plugin = ClaudeTtyPlugin()
    _stub(plugin)
    runtime, commands = _tty_runtime(tmp_path)
    parent = _session(status=SessionStatus.IDLE, launch_env=dict(TOKEN_ENV))
    promoted = _session(status=SessionStatus.IDLE, launch_env=dict(TOKEN_ENV))
    promoted.id = "aside-1"

    await plugin._launch_resumed_pane(runtime, parent, promoted, "fork-thread")

    assert _opted_out(commands[-1])


async def test_tty_import_opts_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    now = datetime.now(UTC)
    info = ClaudeThreadInfo(
        id="imp-1",
        cwd=str(tmp_path),
        title="t",
        branch=None,
        repo_name="work",
        preview="hello",
        created_at=now,
        updated_at=now,
    )
    monkeypatch.setattr(
        tty_mod, "find_local_claude_thread", lambda thread_id, config_dir=None: info
    )
    plugin = ClaudeTtyPlugin()
    _stub(plugin)
    runtime, commands = _tty_runtime(tmp_path)
    runtime._generate_session_id.return_value = "claude_tty-abcd"
    runtime._session_dir.return_value = tmp_path
    runtime.seed_thread_history = AsyncMock(return_value=0)
    created: dict[str, SessionRecord] = {}
    runtime.storage.create_session.side_effect = lambda s: created.update(s=s)
    runtime.get_session.side_effect = lambda _id: created["s"]

    await plugin.import_thread(
        runtime,
        ClaudeThreadImportRequest(thread_id="imp-1", launch_env=dict(TOKEN_ENV)),
    )

    assert "--resume" in commands[-1] and _opted_out(commands[-1])


# ── the structured transport and side questions ───────────────────────────────


async def test_structured_restore_passes_the_opt_out(tmp_path: Path) -> None:
    plugin = ClaudeCodePlugin()
    real = _real_runtime(tmp_path)
    runtime = MagicMock()
    runtime._agent_process_env.side_effect = real._agent_process_env
    runtime.questions.reconcile = AsyncMock()
    runtime._record_system_event = AsyncMock()
    runtime._find_launch_target.return_value = None
    runtime.settings = real.settings
    session = _session(launch_env=dict(TOKEN_ENV))
    session.transport = "claude_cli"
    session.transport_state = {"thread_id": "thread-1", "slash_commands": ["/x"]}
    adapter = MagicMock()
    adapter.restore_session = AsyncMock()
    adapter.register_rate_limit_probe = AsyncMock()
    plugin.adapter = adapter

    await plugin.restore_session(runtime, session)

    env = adapter.restore_session.await_args.kwargs["launch_env"]
    assert env[OPT_OUT] == "1" and env["ANTHROPIC_AUTH_TOKEN"] == "not-a-token"


def test_side_question_env_is_the_lookup_env(tmp_path: Path) -> None:
    # fork_aside builds its one-shot env with account_lookup_env (see
    # side_question.py), so the funnel test above is the one-shot's guarantee.
    runtime = _real_runtime(tmp_path)

    env = runtime.account_lookup_env("claude_code", dict(TOKEN_ENV))

    assert env[OPT_OUT] == "1"
