import os
import socket
from collections.abc import Iterator

import pytest
from service_guard import ServiceGuard


def _waypoint_variables() -> list[str]:
    return [name for name in os.environ if name.startswith("WAYPOINT")]


# The developer's shell may belong to a running stack, whose variables name its
# hosts, ports and state. Dropped before the test modules are imported, and again
# for each test.
for _name in _waypoint_variables():
    del os.environ[_name]


def _free_ports() -> tuple[int, int]:
    with socket.socket() as first, socket.socket() as second:
        first.bind(("127.0.0.1", 0))
        second.bind(("127.0.0.1", 0))
        return first.getsockname()[1], second.getsockname()[1]


@pytest.fixture(autouse=True)
def service_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[ServiceGuard]:
    """No test reaches the developer's stack through its variables, home
    directory, checkout or commands, and every bind host points at loopback."""
    for name in _waypoint_variables():
        monkeypatch.delenv(name)
    root = tmp_path_factory.mktemp("isolation")
    (root / "home").mkdir()
    (root / "checkout").mkdir()
    guard = ServiceGuard(root)
    backend_port, frontend_port = _free_ports()
    # A test config with no PATH of its own resolves commands through this.
    monkeypatch.setattr(os, "defpath", f"{guard.bin_dir}{os.pathsep}{os.defpath}")
    for name, value in {
        "PATH": guard.path,
        "HOME": str(root / "home"),
        "WAYPOINT_HOME": str(root / "checkout"),
        "WAYPOINTCTL_STATE_DIR": str(root / "state"),
        "WAYPOINT_STACK_BACKEND_HOST": "127.0.0.1",
        "WAYPOINT_STACK_BACKEND_PORT": str(backend_port),
        "WAYPOINT_STACK_FRONTEND_HOST": "127.0.0.1",
        "WAYPOINT_STACK_FRONTEND_PORT": str(frontend_port),
        "WAYPOINT_STACK_CONTROL_HOST": "127.0.0.1",
        "WAYPOINT_STACK_CONTROL_PORT": "0",
        "WAYPOINT_STACK_CAFFEINATE": "0",
    }.items():
        monkeypatch.setenv(name, value)
    yield guard
    if calls := guard.take():
        pytest.fail(f"the test tried to start a real service: {calls}")
