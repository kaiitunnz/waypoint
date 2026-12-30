import os
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from service_guard import ServiceGuard

from waypointctl.session_env import SESSION_VARIABLES


def _waypoint_variables() -> list[str]:
    return [name for name in os.environ if name.startswith("WAYPOINT")]


# The developer's shell may belong to a running stack, whose variables name its
# hosts, ports and state. Dropped before the test modules are imported, and again
# for each test.
for _name in _waypoint_variables():
    del os.environ[_name]


@pytest.fixture(autouse=True)
def service_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[ServiceGuard]:
    """No test reaches the developer's stack, and every bind host is loopback."""
    for name in _waypoint_variables():
        monkeypatch.delenv(name)
    # The tests may run inside an agent's session, which changes what a daemon
    # start does.
    for name in SESSION_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    # It would point a test's checkout at the developer's backend environment.
    monkeypatch.delenv("UV_PROJECT_ENVIRONMENT", raising=False)
    root = tmp_path_factory.mktemp("isolation")
    (root / "home").mkdir()
    (root / "checkout").mkdir()
    guard = ServiceGuard(root)
    monkeypatch.setenv("PATH", str(guard.bin_dir), prepend=os.pathsep)
    # A test config with no PATH of its own resolves commands through this.
    monkeypatch.setattr(os, "defpath", f"{guard.bin_dir}{os.pathsep}{os.defpath}")
    for name, value in {
        "HOME": str(root / "home"),
        "WAYPOINT_HOME": str(root / "checkout"),
        "WAYPOINTCTL_STATE_DIR": str(root / "state"),
        "WAYPOINT_STACK_BACKEND_HOST": "127.0.0.1",
        # Nothing listens on port 0, so no test finds the developer's services.
        "WAYPOINT_STACK_BACKEND_PORT": "0",
        "WAYPOINT_STACK_FRONTEND_HOST": "127.0.0.1",
        "WAYPOINT_STACK_FRONTEND_PORT": "0",
        "WAYPOINT_STACK_CONTROL_HOST": "127.0.0.1",
        "WAYPOINT_STACK_CONTROL_PORT": "0",
        "WAYPOINT_STACK_CAFFEINATE": "0",
    }.items():
        monkeypatch.setenv(name, value)
    yield guard
    if calls := guard.take():
        pytest.fail(f"the test tried to start a real service: {calls}")


@pytest.fixture
def state_dir(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    # AF_UNIX paths are capped at ~104 chars on macOS, so pytest's tmp_path
    # can be too deep. Use a short root.
    path = Path(tempfile.mkdtemp(prefix="wpctl-", dir="/tmp"))
    monkeypatch.setenv("WAYPOINTCTL_STATE_DIR", str(path))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)
