"""Sessions do not inherit Waypoint's credentials, and still sign in."""

import asyncio
import os
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from typer.testing import CliRunner

from waypoint.api import create_app
from waypoint.auth import TokenStore, ensure_cli_token
from waypoint.cli import app as cli
from waypoint.cli_token import cli_token_path, write_cli_token
from waypoint.client import WaypointClient
from waypoint.credentials import Credentials
from waypoint.runtime import SessionRuntime
from waypoint.settings import (
    NotificationSettings,
    Settings,
    TelegramChannelConfig,
    load_settings,
)
from waypoint.storage import Storage

_NAMES = (
    "WAYPOINT_PASSWORD",
    "WAYPOINT_TOKEN",
    "WAYPOINT_TELEGRAM_BOT_TOKEN",
    "LUMID_TOKENS",
    "TS_AUTHKEY",
    "OTHER_BOT_TOKEN",
)


def _settings(tmp_path: Path) -> Settings:
    settings = Settings(
        data_dir=tmp_path / "data",
        password="made-up",
        notifications=NotificationSettings(
            channels=[
                TelegramChannelConfig(
                    id="other", enabled=False, bot_token_env="OTHER_BOT_TOKEN"
                )
            ]
        ),
    )
    settings.ensure_dirs()
    return settings


@pytest.fixture
def exported(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _NAMES:
        monkeypatch.setenv(name, f"made-up-{name.lower()}")


@pytest.mark.parametrize("name", ["", "A=B", "two words", "-i"])
def test_a_bot_token_env_that_names_no_variable_is_refused(name: str) -> None:
    with pytest.raises(ValidationError, match="valid environment variable name"):
        TelegramChannelConfig(id="t", bot_token_env=name)


@pytest.mark.usefixtures("exported")
def test_the_credentials_leave_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENCODE_API_KEY", "made-up-agent-key")

    credentials = Credentials.capture(_settings(tmp_path))

    assert set(_NAMES) <= set(credentials.names)
    assert not set(_NAMES) & set(os.environ)
    # An agent's own key, with no provider entry naming it.
    assert os.environ["OPENCODE_API_KEY"] == "made-up-agent-key"
    assert credentials.get("OTHER_BOT_TOKEN") == "made-up-other_bot_token"


@pytest.mark.usefixtures("exported")
def test_an_agent_started_by_the_runtime_gets_none_of_them(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    runtime = SessionRuntime(settings, Storage(settings.database_path))

    assert not set(_NAMES) & set(os.environ)
    assert not set(_NAMES) & set(runtime.account_lookup_env("codex", {}))
    # A pane of a tmux server that was running keeps the server's environment.
    assert set(_NAMES) <= set(runtime.tmux._unset_env)


def test_a_session_of_a_server_given_its_own_config_can_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "own.yaml").write_text("default_backend: codex\ndata_dir: data\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WAYPOINT_PASSWORD", "made-up")
    served: list[FastAPI] = []
    inherited: dict[str, str] = {}

    def serve(server: FastAPI, **_kwargs: object) -> None:
        served.append(server)
        inherited.update(os.environ)

    monkeypatch.setattr("waypoint.cli.uvicorn.run", serve)
    # ``serve`` writes to the environment it runs in.
    monkeypatch.setattr(os, "environ", dict(os.environ))

    result = CliRunner().invoke(cli, ["--config", "own.yaml", "serve"])

    assert result.exit_code == 0, result.output
    assert "WAYPOINT_PASSWORD" not in inherited
    pane = served[0].state.context.runtime.tmux._set_env
    assert pane == {
        "WAYPOINT_DATA_DIR": str(tmp_path / "data"),
        "WAYPOINT_CONFIG_PATH": str(tmp_path / "own.yaml"),
    }
    assert pane.items() <= inherited.items()

    # A session runs in its own directory, with what the server hands on.
    (tmp_path / "project").mkdir()
    monkeypatch.chdir(tmp_path / "project")
    monkeypatch.setattr(os, "environ", inherited)
    refuses = httpx.MockTransport(lambda _request: httpx.Response(401))
    client = WaypointClient(
        load_settings(), client=httpx.Client(transport=refuses, base_url="http://test")
    )
    assert client.token() == (tmp_path / "data" / "cli-token").read_text()


def test_the_token_file_is_kept_valid(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    tokens = TokenStore(settings, Storage(settings.database_path))
    path = cli_token_path(settings)

    ensure_cli_token(settings, tokens)
    first = path.read_text()
    assert tokens.validate(first)
    assert path.stat().st_mode & 0o777 == 0o600

    ensure_cli_token(settings, tokens)
    assert path.read_text() == first

    for stale in ("", "expired-or-unknown"):
        write_cli_token(settings, stale)
        ensure_cli_token(settings, tokens)
        assert tokens.validate(path.read_text())
    path.unlink()
    ensure_cli_token(settings, tokens)
    assert tokens.validate(path.read_text())


async def test_a_running_backend_restores_a_lost_token_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("waypoint.auth.CLI_TOKEN_CHECK_SECONDS", 0.05)
    settings = _settings(tmp_path)
    app = create_app(settings)
    path = cli_token_path(settings)

    async with asyncio.timeout(10), app.router.lifespan_context(app):
        while not path.exists():
            await asyncio.sleep(0.01)
        path.unlink()
        while not path.exists():
            await asyncio.sleep(0.01)
        assert app.state.context.tokens.validate(path.read_text())
