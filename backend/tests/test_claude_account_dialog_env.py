"""Claude is launched with the account-dialog opt-out on every path that starts it
on an existing thread, and a session's launch env can still turn it back on."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple
from unittest.mock import AsyncMock, MagicMock

import pytest

from waypoint.backends.claude_code import forking
from waypoint.backends.claude_code.plugin import ClaudeCodePlugin
from waypoint.backends.claude_code.schemas import ClaudeThreadImportRequest
from waypoint.backends.claude_code.threads import ClaudeThreadInfo
from waypoint.backends.claude_tty import plugin as tty_mod
from waypoint.backends.claude_tty.plugin import ClaudeTtyPlugin
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.runtime import SessionRuntime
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


def _ssh_target(**remote_env: str) -> SshLaunchTargetConfig:
    return SshLaunchTargetConfig(
        id="box", name="Box", ssh_destination="me@example.com", remote_env=remote_env
    )


def _session(
    *,
    status: SessionStatus = SessionStatus.EXITED,
    launch_env: dict[str, str] | None = None,
) -> SessionRecord:
    # A config dir of its own keeps the thread lookups off the real home.
    env = {"CLAUDE_CONFIG_DIR": "/nonexistent/claude-config", **(launch_env or {})}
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
        launch_env=env,
    )


class _Tty(NamedTuple):
    plugin: ClaudeTtyPlugin
    runtime: MagicMock
    commands: list[list[str]]


@pytest.fixture
def tty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Tty:
    """A plugin with its tailer and probes stubbed, over a mocked runtime whose
    launch command is built by a real one."""
    plugin = ClaudeTtyPlugin()
    monkeypatch.setattr(plugin, "_start_tailer", MagicMock())
    monkeypatch.setattr(plugin, "_spawn_rate_limit_watcher", MagicMock())
    monkeypatch.setattr(plugin, "_cancel_tailer", AsyncMock())
    monkeypatch.setattr(plugin, "drop_pending_approval", AsyncMock())
    monkeypatch.setattr(plugin, "_conversation_exists", AsyncMock(return_value=True))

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
    runtime.record_fork_note = AsyncMock()
    runtime.storage.list_sessions.return_value = []
    runtime.drop_pending_approval = AsyncMock()
    return _Tty(plugin, runtime, commands)


def _opted_out(command: list[str]) -> bool:
    return f"{OPT_OUT}=1" in command


# ── the env funnels ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("backend", ["claude_code", "claude_tty"])
def test_claude_process_env_opts_out_unless_the_launch_env_says_otherwise(
    tmp_path: Path, backend: str
) -> None:
    runtime = _real_runtime(tmp_path)

    env = runtime._agent_process_env(backend, dict(TOKEN_ENV), session_id="s1")
    assert env[OPT_OUT] == "1"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "not-a-token"
    assert env["CLAUDE_CODE_NO_FLICKER"] == "1"

    # The launch env overrides the default, not the env the agent requires.
    off = runtime._agent_process_env(
        backend, {OPT_OUT: "0", "CLAUDE_CODE_NO_FLICKER": "0"}
    )
    assert off[OPT_OUT] == "0"
    assert off["CLAUDE_CODE_NO_FLICKER"] == "1"


@pytest.mark.parametrize("backend", ["codex", "opencode", "tmux"])
def test_other_agents_get_no_claude_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    # Waypoint's own Claude sessions export OPT_OUT to every process they run.
    monkeypatch.delenv(OPT_OUT, raising=False)
    runtime = _real_runtime(tmp_path)

    assert OPT_OUT not in runtime._agent_process_env(backend, {})
    assert OPT_OUT not in runtime.account_lookup_env(backend, {})


def test_account_lookup_env_carries_the_opt_out_locally_and_remotely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Waypoint's own default decides, not whatever the backend process inherited.
    monkeypatch.setenv(OPT_OUT, "0")
    runtime = _real_runtime(tmp_path)

    assert runtime.account_lookup_env("claude_code", {})[OPT_OUT] == "1"
    remote = runtime.account_lookup_env("claude_code", {}, launch_target=_ssh_target())
    assert remote[OPT_OUT] == "1"
    overridden = runtime.account_lookup_env("claude_code", {OPT_OUT: "0"})
    assert overridden[OPT_OUT] == "0"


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


def test_a_launch_targets_remote_env_sits_between_the_default_and_the_launch_env(
    tmp_path: Path,
) -> None:
    runtime = _real_runtime(tmp_path)
    target = _ssh_target(
        **{OPT_OUT: "0", "REMOTE_ONLY": "1", "CLAUDE_CODE_NO_FLICKER": "0"}
    )

    env = runtime._agent_process_env(
        "claude_tty", dict(TOKEN_ENV), launch_target=target
    )
    assert env[OPT_OUT] == "0" and env["REMOTE_ONLY"] == "1"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "not-a-token"
    # The agent's required env beats the target's.
    assert env["CLAUDE_CODE_NO_FLICKER"] == "1"

    # A session's launch env beats the target's.
    mine = runtime._agent_process_env(
        "claude_tty", {OPT_OUT: "1"}, launch_target=target
    )
    assert mine[OPT_OUT] == "1" and mine["REMOTE_ONLY"] == "1"

    # A local launch has no target, so it keeps the default.
    assert runtime._agent_process_env("claude_tty", {})[OPT_OUT] == "1"


def test_the_account_lookup_layers_a_remote_target_the_same_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCAL_ONLY", "1")
    runtime = _real_runtime(tmp_path)
    target = _ssh_target(**{OPT_OUT: "0", "REMOTE_ONLY": "1"})

    env = runtime.account_lookup_env(
        "claude_code", dict(TOKEN_ENV), launch_target=target
    )
    assert env[OPT_OUT] == "0" and env["REMOTE_ONLY"] == "1"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "not-a-token"
    assert "LOCAL_ONLY" not in env

    mine = runtime.account_lookup_env(
        "claude_code", {OPT_OUT: "1"}, launch_target=target
    )
    assert mine[OPT_OUT] == "1"
    # A lookup on this host has no target, so the target's env is not in it.
    local = runtime.account_lookup_env("claude_code", {})
    assert local[OPT_OUT] == "1" and "REMOTE_ONLY" not in local


def test_a_remote_command_carries_the_launch_targets_remote_env(
    tmp_path: Path,
) -> None:
    runtime = _real_runtime(tmp_path)
    target = _ssh_target(**{OPT_OUT: "0", "REMOTE_ONLY": "1"})

    def command(launch_env: dict[str, str]) -> str:
        return runtime._command_for_backend(
            "claude_tty",
            ["--resume", "t"],
            launch_target=target,
            cwd="~/work",
            allocate_tty=True,
            launch_env=launch_env,
        )[-1]

    theirs = command({})
    assert f"{OPT_OUT}=0" in theirs and "REMOTE_ONLY=1" in theirs
    assert f"{OPT_OUT}=1" not in theirs
    assert f"{OPT_OUT}=1" in command({OPT_OUT: "1"})


# ── every claude_tty path that starts claude on a thread ──────────────────────


async def test_tty_create_session_opts_out(tty: _Tty, tmp_path: Path) -> None:
    tty.runtime.get_session.side_effect = lambda _id: _session()

    await tty.plugin.create_session(
        tty.runtime,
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

    assert _opted_out(tty.commands[-1])


async def test_tty_reattach_opts_out(tty: _Tty) -> None:
    session = _session(launch_env=dict(TOKEN_ENV))
    tty.runtime.get_session.return_value = session

    await tty.plugin.restore_session(tty.runtime, session)

    assert "--resume" in tty.commands[-1] and _opted_out(tty.commands[-1])


async def test_tty_control_swap_opts_out(tty: _Tty) -> None:
    session = _session(status=SessionStatus.IDLE, launch_env=dict(TOKEN_ENV))
    tty.runtime.get_session.return_value = session

    await tty.plugin.apply_model(tty.runtime, session, model="opus")

    assert _opted_out(tty.commands[-1])


async def test_tty_fork_opts_out(
    tty: _Tty, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(forking, "copy_for_fork", AsyncMock(return_value=None))
    source = _session(status=SessionStatus.IDLE, launch_env=dict(TOKEN_ENV))
    tty.runtime.get_session.side_effect = lambda _id: source
    tty.runtime.storage.create_session = MagicMock()

    await tty.plugin.fork_session(
        tty.runtime,
        source,
        new_session_id="fork-1",
        title="f",
        raw_log=tmp_path / "raw.log",
        structured_log=tmp_path / "events.jsonl",
    )

    assert "--fork-session" in tty.commands[-1] and _opted_out(tty.commands[-1])


async def test_tty_side_question_promotion_opts_out(tty: _Tty) -> None:
    parent = _session(status=SessionStatus.IDLE, launch_env=dict(TOKEN_ENV))
    promoted = _session(status=SessionStatus.IDLE, launch_env=dict(TOKEN_ENV))
    promoted.id = "aside-1"

    await tty.plugin._launch_resumed_pane(tty.runtime, parent, promoted, "fork-thread")

    assert _opted_out(tty.commands[-1])


async def test_tty_import_opts_out(
    tty: _Tty, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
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
    runtime = tty.runtime
    runtime._generate_session_id.return_value = "claude_tty-abcd"
    runtime._session_dir.return_value = tmp_path
    runtime.seed_thread_history = AsyncMock(return_value=0)
    created: dict[str, SessionRecord] = {}
    runtime.storage.create_session.side_effect = lambda s: created.update(s=s)
    runtime.get_session.side_effect = lambda _id: created["s"]

    await tty.plugin.import_thread(
        runtime,
        ClaudeThreadImportRequest(thread_id="imp-1", launch_env=dict(TOKEN_ENV)),
    )

    assert "--resume" in tty.commands[-1] and _opted_out(tty.commands[-1])


# ── the structured transport and side questions ───────────────────────────────


async def test_structured_restore_on_a_remote_target_layers_its_remote_env(
    tmp_path: Path,
) -> None:
    plugin = ClaudeCodePlugin()
    real = _real_runtime(tmp_path)
    runtime = MagicMock()
    runtime._agent_process_env.side_effect = real._agent_process_env
    runtime.questions.reconcile = AsyncMock()
    runtime._record_system_event = AsyncMock()
    runtime._find_launch_target.return_value = _ssh_target(
        **{OPT_OUT: "0", "REMOTE_ONLY": "1"}
    )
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
    assert env[OPT_OUT] == "0" and env["REMOTE_ONLY"] == "1"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "not-a-token"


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
