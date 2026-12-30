"""The ``waypoint`` CLI run against a handler that stands in for its server."""

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner, Result

from waypoint.cli import app
from waypoint.client import WaypointClient
from waypoint.settings import Settings


def run_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
    *args: str,
    env: dict[str, str] | None = None,
) -> Result:
    def client(settings: Settings, **_: object) -> WaypointClient:
        http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
        return WaypointClient(settings, token="t", client=http)

    monkeypatch.setattr("waypoint.cli.WaypointClient", client)
    monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)
    for name, value in (env or {}).items():
        monkeypatch.setenv(name, value)
    config = tmp_path / "waypoint.yaml"
    config.write_text(f"data_dir: {tmp_path / 'cli-data'}\n")
    return CliRunner().invoke(app, ["--config", str(config), *args])
