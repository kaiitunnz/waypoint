"""Sessions do not inherit Waypoint's credentials, and still sign in."""

import asyncio
import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from waypoint.api import create_app
from waypoint.auth import TokenStore, ensure_cli_token
from waypoint.client import cli_token_path, write_cli_token
from waypoint.credentials import Credentials
from waypoint.runtime import SessionRuntime
from waypoint.settings import NotificationSettings, Settings, TelegramChannelConfig
from waypoint.storage import Storage

_NAMES = (
    "WAYPOINT_PASSWORD",
    "WAYPOINT_TOKEN",
    "WAYPOINT_TELEGRAM_BOT_TOKEN",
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


@pytest.mark.parametrize("name", ["", "A=B"])
def test_a_bot_token_env_that_names_no_variable_is_refused(name: str) -> None:
    with pytest.raises(ValidationError, match="must name an environment variable"):
        TelegramChannelConfig(id="t", bot_token_env=name)


@pytest.mark.usefixtures("exported")
def test_the_credentials_leave_the_environment(tmp_path: Path) -> None:
    credentials = Credentials.capture(_settings(tmp_path))

    assert set(_NAMES) <= set(credentials.names)
    assert not set(_NAMES) & set(os.environ)
    assert credentials.get("OTHER_BOT_TOKEN") == "made-up-other_bot_token"


@pytest.mark.usefixtures("exported")
def test_an_agent_started_by_the_runtime_gets_none_of_them(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    runtime = SessionRuntime(settings, Storage(settings.database_path))

    assert not set(_NAMES) & set(os.environ)
    assert not set(_NAMES) & set(runtime.account_lookup_env("codex", {}))
    # A pane of a tmux server that was running keeps the server's environment.
    command = runtime._command_for_backend("codex", [], cwd=str(tmp_path))
    assert command[0] == "env"
    for name in _NAMES:
        assert command[command.index(name) - 1] == "-u"
    # And the windows opened in it later.
    assert set(_NAMES) <= set(runtime.tmux._unset_env)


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
    monkeypatch.setattr("waypoint.api.CLI_TOKEN_CHECK_SECONDS", 0.05)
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
