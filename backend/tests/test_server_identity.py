"""This server's id and name, and signing a token out."""

from pathlib import Path
from typing import Any

import httpx
import pytest

from waypoint.api import create_app
from waypoint.item_streams import MERGES_ITEMS_HEALTH_KEY
from waypoint.links.wire import LINKS_HEALTH_KEY
from waypoint.server_identity import (
    SERVER_ID_HEALTH_KEY,
    default_server_name,
    is_server_name,
)
from waypoint.settings import Settings
from waypoint.storage import Storage
from waypoint.tool_pictures import KEEPS_TOOL_PICTURES_HEALTH_KEY


def _client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_the_id_survives_a_restart_and_differs_between_databases(
    tmp_path: Path,
) -> None:
    first = Storage(tmp_path / "one.db").server_identity()
    again = Storage(tmp_path / "one.db").server_identity()
    other = Storage(tmp_path / "two.db").server_identity()

    assert again == first
    assert other.id != first.id
    assert is_server_name(first.name)


def test_a_rename_persists(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "one.db")
    storage.rename_server("build-box")

    assert Storage(tmp_path / "one.db").server_identity().name == "build-box"


@pytest.mark.parametrize(
    ("hostname", "name"),
    [
        ("devbox", "devbox"),
        ("Devbox.tail1234.ts.net", "Devbox"),
        ("192.168.1.20", "192.168.1.20"),
        ("my box (old)", "my-box-old"),
        ("-leading.local", "leading"),
        ("ünïcode", "n-code"),
        ("x" * 60, "x" * 32),
        ("---", "waypoint"),
        ("", "waypoint"),
    ],
)
def test_a_host_name_becomes_a_server_name(hostname: str, name: str) -> None:
    assert default_server_name(hostname) == name
    assert is_server_name(name)


@pytest.mark.parametrize(
    "name", ["", "a b", "-x", ".x", "x@y", "x/y", "x;y", "x$y", "x" * 33, "x\n"]
)
def test_bad_names_are_refused(name: str) -> None:
    assert not is_server_name(name)


async def test_the_server_routes_need_a_sign_in(tmp_path: Path) -> None:
    app = create_app(Settings(data_dir=tmp_path / "data"))
    async with _client(app) as client:
        assert (await client.get("/api/server")).status_code == 401
        patched = await client.patch("/api/server", json={"name": "x"})
        assert patched.status_code == 401
        assert (await client.post("/api/auth/logout")).status_code == 401


async def test_health_says_the_id_to_anyone_and_nothing_else_of_the_server(
    tmp_path: Path,
) -> None:
    app = create_app(Settings(data_dir=tmp_path / "data"))
    async with _client(app) as client:
        health = (await client.get("/health")).json()
    identity = app.state.context.storage.server_identity()

    assert health[SERVER_ID_HEALTH_KEY] == identity.id
    assert set(health) == {
        "status",
        SERVER_ID_HEALTH_KEY,
        MERGES_ITEMS_HEALTH_KEY,
        KEEPS_TOOL_PICTURES_HEALTH_KEY,
        LINKS_HEALTH_KEY,
    }


async def test_reading_and_renaming_the_server(tmp_path: Path) -> None:
    app = create_app(Settings(data_dir=tmp_path / "data"))
    token = app.state.context.tokens.issue().token
    async with _client(app) as client:
        before = (await client.get("/api/server", headers=_auth(token))).json()
        renamed = await client.patch(
            "/api/server", json={"name": "build-box"}, headers=_auth(token)
        )
        refused = await client.patch(
            "/api/server", json={"name": "no spaces"}, headers=_auth(token)
        )
        after = (await client.get("/api/server", headers=_auth(token))).json()

    assert set(before) == {"id", "name", "version"}
    assert renamed.json() == {**before, "name": "build-box"}
    assert refused.status_code == 422
    assert after == renamed.json()


async def test_signing_out_ends_only_the_token_used(tmp_path: Path) -> None:
    app = create_app(Settings(data_dir=tmp_path / "data"))
    tokens = app.state.context.tokens
    gone, kept = tokens.issue().token, tokens.issue().token
    async with _client(app) as client:
        assert (
            await client.post("/api/auth/logout", headers=_auth(gone))
        ).status_code == 204
        assert (await client.get("/api/me", headers=_auth(gone))).status_code == 401
        assert (await client.get("/api/server", headers=_auth(kept))).status_code == 200
