"""The token file the same-host ``waypoint`` CLI signs in with."""

import asyncio
import logging
from pathlib import Path

from waypoint.auth import TokenStore
from waypoint.settings import Settings

log = logging.getLogger("waypoint.cli_token")

CLI_TOKEN_FILENAME = "cli-token"
# How often the running server checks the file.
CLI_TOKEN_CHECK_SECONDS = 30.0


def cli_token_path(settings: Settings) -> Path:
    return settings.data_dir / CLI_TOKEN_FILENAME


def write_cli_token(settings: Settings, token: str) -> Path:
    """Persist ``token`` to the local token file with 0600 permissions."""
    path = cli_token_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(token, encoding="utf-8")
    path.chmod(0o600)
    return path


def ensure_cli_token(settings: Settings, tokens: TokenStore) -> None:
    """Write a new token file where the one there is missing or invalid. The
    ``waypoint`` CLI inside a session signs in with it, as a session does not
    inherit the password."""
    try:
        current = cli_token_path(settings).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        current = ""
    if not tokens.validate(current):
        write_cli_token(settings, tokens.issue().token)


async def keep_cli_token(settings: Settings, tokens: TokenStore) -> None:
    """Keep the file valid for as long as the server runs."""
    while True:
        try:
            ensure_cli_token(settings, tokens)
        except Exception:
            log.exception("could not keep the CLI token file")
        await asyncio.sleep(CLI_TOKEN_CHECK_SECONDS)
