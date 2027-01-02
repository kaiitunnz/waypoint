import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException

from waypoint.auth import (
    TokenStore,
    ensure_cli_token,
    renew_cli_token,
    require_app_token,
)
from waypoint.cli_token import cli_token_path, write_cli_token
from waypoint.schemas import TokenKind
from waypoint.settings import Settings
from waypoint.storage import Storage


def make_store(tmp_path) -> TokenStore:
    settings = Settings(data_dir=tmp_path / "data", token_ttl_seconds=60 * 60 * 24)
    settings.ensure_dirs()
    storage = Storage(settings.database_path)
    return TokenStore(settings, storage)


def test_validate_refreshes_when_more_than_half_consumed(tmp_path) -> None:
    store = make_store(tmp_path)
    issued = store.issue()
    # Backdate the token so well over half the TTL has elapsed.
    aged = datetime.now(UTC) - timedelta(hours=18)
    store.storage.refresh_token_expiry(issued.token, aged + timedelta(hours=24))
    before = store.storage.get_token_expiry(issued.token)
    assert before is not None

    assert store.validate(issued.token) is True

    after = store.storage.get_token_expiry(issued.token)
    assert after is not None
    assert after > before


def test_validate_does_not_refresh_when_freshly_issued(tmp_path) -> None:
    store = make_store(tmp_path)
    issued = store.issue()
    before = store.storage.get_token_expiry(issued.token)

    assert store.validate(issued.token) is True

    after = store.storage.get_token_expiry(issued.token)
    assert after == before


def test_validate_rejects_expired_token(tmp_path) -> None:
    store = make_store(tmp_path)
    issued = store.issue()
    store.storage.refresh_token_expiry(
        issued.token, datetime.now(UTC) - timedelta(seconds=1)
    )

    assert store.validate(issued.token) is False
    assert store.storage.get_token_expiry(issued.token) is None


def test_tokens_keep_who_they_are_for(tmp_path) -> None:
    store = make_store(tmp_path)

    assert store.storage.get_token_kind(store.issue().token) is TokenKind.APP
    assert (
        store.storage.get_token_kind(store.issue(TokenKind.CLI).token) is TokenKind.CLI
    )


def test_cli_token_is_marked_as_the_clis(tmp_path) -> None:
    store = make_store(tmp_path)
    # A file an older server wrote holds a token of the default kind.
    old = store.issue().token
    write_cli_token(store.settings, old)

    ensure_cli_token(store.settings, store)

    assert cli_token_path(store.settings).read_text() == old
    assert store.storage.get_token_kind(old) is TokenKind.CLI


def test_renewing_the_cli_token_retires_the_old_one(tmp_path) -> None:
    store = make_store(tmp_path)
    old = store.issue().token
    write_cli_token(store.settings, old)

    renew_cli_token(store.settings, store)

    new = cli_token_path(store.settings).read_text()
    assert new != old
    assert store.storage.get_token_kind(old) is TokenKind.CLI
    assert store.storage.get_token_kind(new) is TokenKind.CLI


def test_app_routes_refuse_the_cli_token(tmp_path) -> None:
    store = make_store(tmp_path)
    app = store.issue().token
    cli = store.issue(TokenKind.CLI).token

    assert require_app_token(f"Bearer {app}", store, "in the app") == app
    with pytest.raises(HTTPException) as refused:
        require_app_token(f"Bearer {cli}", store, "in the app")
    assert (refused.value.status_code, refused.value.detail) == (403, "in the app")
    with pytest.raises(HTTPException) as unknown:
        require_app_token("Bearer nonsense", store, "in the app")
    assert unknown.value.status_code == 401


def test_a_database_from_an_older_server_gains_the_kind(tmp_path) -> None:
    path = tmp_path / "waypoint.db"
    connection = sqlite3.connect(path)
    connection.execute(
        "CREATE TABLE auth_tokens (token TEXT PRIMARY KEY, expires_at TEXT NOT NULL, "
        "created_at TEXT NOT NULL)"
    )
    connection.execute(
        "INSERT INTO auth_tokens VALUES ('old', '2999-01-01T00:00:00+00:00', 'x')"
    )
    connection.commit()
    connection.close()

    assert Storage(path).get_token_kind("old") is TokenKind.APP
