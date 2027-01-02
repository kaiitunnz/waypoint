import asyncio
import logging
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated

from fastapi import Header, HTTPException, status

from waypoint.cli_token import cli_token_path, write_cli_token
from waypoint.schemas import LoginResponse, TokenKind
from waypoint.settings import Settings
from waypoint.storage import Storage

log = logging.getLogger("waypoint.auth")

# How often the running server checks the CLI's token file.
CLI_TOKEN_CHECK_SECONDS = 30.0


class TokenStore:
    def __init__(self, settings: Settings, storage: Storage) -> None:
        self.settings = settings
        self.storage = storage
        self.storage.purge_expired_tokens(datetime.now(UTC))

    def issue(self, kind: TokenKind = TokenKind.APP) -> LoginResponse:
        expires_at = datetime.now(UTC) + timedelta(
            seconds=self.settings.token_ttl_seconds
        )
        token = secrets.token_urlsafe(32)
        self.storage.insert_token(token, expires_at, kind)
        return LoginResponse(token=token, expires_at=expires_at)

    def revoke(self, token: str) -> None:
        self.storage.delete_token(token)

    def validate(self, token: str) -> bool:
        expires_at = self.storage.get_token_expiry(token)
        if expires_at is None:
            return False
        now = datetime.now(UTC)
        if expires_at < now:
            self.storage.delete_token(token)
            return False
        # Sliding refresh: extend the expiry once more than half the TTL has
        # been consumed so an actively-used token never silently lapses while
        # the user is away long enough for iOS to evict localStorage.
        ttl = timedelta(seconds=self.settings.token_ttl_seconds)
        if expires_at - now < ttl / 2:
            self.storage.refresh_token_expiry(token, now + ttl)
        return True


def ensure_cli_token(settings: Settings, tokens: TokenStore) -> None:
    """Write a new token file where the one there is missing or invalid. The
    ``waypoint`` CLI inside a session signs in with it, as a session does not
    inherit the password."""
    if not tokens.validate(_retire_cli_file_token(settings, tokens)):
        write_cli_token(settings, tokens.issue(TokenKind.CLI).token)


def renew_cli_token(settings: Settings, tokens: TokenStore) -> Path:
    """Write a new token file, whatever the one there holds."""
    _retire_cli_file_token(settings, tokens)
    return write_cli_token(settings, tokens.issue(TokenKind.CLI).token)


def _retire_cli_file_token(settings: Settings, tokens: TokenStore) -> str:
    """The token in the CLI's file, marked as the CLI's whoever issued it."""
    try:
        current = cli_token_path(settings).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""
    tokens.storage.mark_cli_token(current)
    return current


async def keep_cli_token(settings: Settings, tokens: TokenStore) -> None:
    """Keep the CLI's token file valid for as long as the server runs."""
    while True:
        try:
            ensure_cli_token(settings, tokens)
        except Exception:
            log.exception("could not keep the CLI token file")
        await asyncio.sleep(CLI_TOKEN_CHECK_SECONDS)


def parse_bearer_token(value: str | None) -> str | None:
    if not value:
        return None
    prefix = "Bearer "
    if not value.startswith(prefix):
        return None
    return value[len(prefix) :]


def require_token(
    authorization: Annotated[str | None, Header()] = None,
    token_store: TokenStore | None = None,
) -> str:
    if token_store is None:
        raise RuntimeError("token store dependency not bound")
    token = parse_bearer_token(authorization)
    if token is None or not token_store.validate(token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid token"
        )
    return token


def require_app_token(
    authorization: str | None, token_store: TokenStore, refusal: str
) -> str:
    """A sign-in from the app: the CLI's token is refused with ``refusal``."""
    token = require_token(authorization, token_store)
    if token_store.storage.get_token_kind(token) is not TokenKind.APP:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=refusal)
    return token
