import os
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_cli_guard import AgentCliGuard
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.workspace_fs import (
    LocalWorkspaceFilesystem,
    RemoteWorkspaceFilesystem,
    WorkspaceFilesystem,
)
from waypoint.workspace_preview import DEFAULT_WORKSPACE_DENYLIST


def _host_waypoint_variables() -> list[str]:
    return [name for name in os.environ if name.startswith("WAYPOINT")]


# The test host may itself run Waypoint, whose variables override any config file
# and point at its own database and stack. Dropped before the test modules are
# imported, and again for each test.
for _name in _host_waypoint_variables():
    del os.environ[_name]


@pytest.fixture(autouse=True)
def isolate_waypoint_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """No test resolves the host's Waypoint: not through its environment, its
    home directory (the default data directory), or the checkout's config file."""
    for name in _host_waypoint_variables():
        monkeypatch.delenv(name)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr("waypoint.settings.DEFAULT_CONFIG_PATH", home / "none.yaml")


@pytest.fixture(autouse=True)
def forbid_agent_cli_processes(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[None]:
    guard = AgentCliGuard([Path(tempfile.gettempdir()), tmp_path_factory.getbasetemp()])
    guard.install(monkeypatch)
    yield
    if guard.spawned:
        pytest.fail(
            f"{request.node.nodeid} tried to start a real agent CLI: "
            f"{sorted(set(guard.spawned))}; stub the call at its plugin seam"
        )


@pytest.fixture(autouse=True)
def isolate_claude_config_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    # Transcript and registry lookups resolve the config dir from this variable
    # when a session names none; a test must never read the host's own.
    monkeypatch.setenv(
        "CLAUDE_CONFIG_DIR", str(tmp_path_factory.mktemp("claude-config"))
    )


@pytest.fixture(autouse=True)
def offline_account_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    # The runtime schedules a live verified-account probe on every
    # profile-scoped launch, import, reattach, and restore. Tests that cover
    # the probe patch this seam themselves.
    async def unverified(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr("waypoint.runtime.probe_account", unverified)
    # A Codex session's rate-limit refresh falls back to running `codex` when it
    # finds no credentials in the test's home.
    monkeypatch.setattr("waypoint.backends.codex.plugin.probe_codex_status", unverified)


@pytest.fixture(autouse=True)
def offline_cli_version(monkeypatch: pytest.MonkeyPatch) -> None:
    # Every claude_tty launch asks the CLI its version; None is what a host
    # without one answers. Tests that cover the version patch this seam
    # themselves.
    monkeypatch.setattr(
        "waypoint.backends.claude_tty.plugin.detect_claude_cli_version",
        lambda *_: None,
    )


@pytest.fixture
def quiet_warming(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "waypoint.runtime.SessionRuntime._warm_command_completions",
        lambda *_, **__: None,
    )


@pytest.fixture
def loopback_target(monkeypatch: pytest.MonkeyPatch) -> SshLaunchTargetConfig:
    """An SSH target that runs its remote commands as local subprocesses."""

    def _build(
        self: SshLaunchTargetConfig, command: list[str], *args: Any, **kwargs: Any
    ) -> tuple[str, ...]:
        assert command[0] == "python3"
        return (sys.executable, *command[1:])

    monkeypatch.setattr(SshLaunchTargetConfig, "build_remote_exec_args", _build)
    return SshLaunchTargetConfig(id="devbox", name="devbox", ssh_destination="devbox")


@pytest.fixture(params=["local", "remote"])
def workspace_fs(
    request: pytest.FixtureRequest, loopback_target: SshLaunchTargetConfig
) -> WorkspaceFilesystem:
    denylist = list(DEFAULT_WORKSPACE_DENYLIST)
    if request.param == "local":
        return LocalWorkspaceFilesystem(denylist, False)
    return RemoteWorkspaceFilesystem(loopback_target, denylist, False)
