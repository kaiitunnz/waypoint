"""What each kind of credential opens: a link's key its own few routes and nothing
else, and those routes nothing but a link's key. The key itself shows nowhere."""

import json
import logging
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIWebSocketRoute
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from link_pair import Network, Server, link, views
from waypoint.links.records import Incoming, Link
from waypoint.links.store import hash_key
from waypoint.schemas import PeerOutcome

PEER_ROUTES = [
    ("GET", "/api/peer/link", None),
    ("GET", "/api/peer/sessions", None),
    ("GET", "/api/peer/sessions/b1", None),
    ("GET", "/api/peer/sessions/b1/events", None),
    (
        "POST",
        "/api/peer/sessions/b1/messages",
        {"message_id": "message-1", "text": "hello"},
    ),
    ("DELETE", "/api/peer/link/invite", None),
]
# What a caller with no sign-in may call.
OPEN_PATHS = {"/health", "/api/auth/login"}


@pytest.fixture
def network() -> Network:
    return Network()


@pytest.fixture
async def alpha(network: Network, tmp_path: Path) -> Server:
    server = Server(network, "alpha", tmp_path / "alpha")
    server.session("a1")
    return server


@pytest.fixture
async def beta(network: Network, tmp_path: Path, alpha: Server) -> Server:
    server = Server(network, "beta", tmp_path / "beta")
    server.session("b1")
    assert (await link(alpha, server)).status_code == 200
    return server


def key_of(server: Server, other: Server) -> str:
    """The key ``server`` calls ``other`` with."""
    stored = server.context.storage.links.get(other.id)
    assert stored is not None and stored.outgoing is not None
    return stored.outgoing.key.get_secret_value()


async def test_the_routes_of_a_link_take_its_key_and_nothing_else(
    alpha: Server, beta: Server
) -> None:
    key = key_of(alpha, beta)
    for token in ("app", "cli", None, "wpl_made-up"):
        for method, path, body in PEER_ROUTES:
            response = await beta.request(method, path, token, json=body)
            assert response.status_code == 401, (method, path, token)
    for method, path, body in PEER_ROUTES:
        response = await beta.request(method, path, key, json=body)
        assert response.status_code == 200, (method, path, response.text)


async def test_an_ended_key_opens_nothing_and_is_told_so(
    alpha: Server, beta: Server
) -> None:
    key = key_of(alpha, beta)
    await beta.request("DELETE", f"/api/links/{alpha.id}?way=in")

    for method, path, body in PEER_ROUTES:
        response = await beta.request(method, path, key, json=body)
        assert response.status_code == 401, (method, path)
        assert response.json()["code"] == "link-ended", (method, path)


def _http_routes(app: FastAPI) -> list[tuple[str, str]]:
    return [
        (method.upper(), re.sub(r"\{[^}]*\}", "x", path))
        for path, operations in app.openapi()["paths"].items()
        for method in operations
    ]


async def test_every_other_route_refuses_a_link_key(
    alpha: Server, beta: Server
) -> None:
    key = key_of(alpha, beta)
    swept = [
        (method, path)
        for method, path in _http_routes(beta.app)
        if path not in OPEN_PATHS and not path.startswith("/api/peer/")
    ]

    assert len(swept) > 100
    for method, path in swept:
        # The routes that serve files read a key or a token from the address.
        response = await beta.request(
            method, path, key, params={"token": key, "key": key, "size": "256"}
        )
        assert response.status_code in (401, 403), (method, path, response.text)


def test_every_socket_refuses_a_link_key(tmp_path: Path) -> None:
    network = Network()
    server = Server(network, "gamma", tmp_path / "gamma")
    server.context.storage.links.save(_incoming_only("wpl_made-up"))
    paths = [
        re.sub(r"\{[^}]*\}", "x", route.path)
        for route in server.app.routes
        if isinstance(route, APIWebSocketRoute)
    ]
    client = TestClient(server.app)

    assert len(paths) >= 3
    for path in paths:
        with pytest.raises(WebSocketDisconnect) as closed:
            with client.websocket_connect(f"{path}?token=wpl_made-up") as socket:
                socket.receive_text()
        assert closed.value.code == 4401, path


def _incoming_only(key: str) -> Link:
    return Link(
        server_id="b" * 32,
        name="build-box",
        incoming=Incoming(key_hash=hash_key(key), read=True, since=datetime.now(UTC)),
    )


async def test_a_server_that_knows_no_links_says_so(
    network: Network, alpha: Server
) -> None:
    class Older(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"status": "ok", "server_id": "c" * 32})

    alpha.context.links.client.transport = Older()

    response = await alpha.request(
        "POST",
        "/api/links/probe",
        json={"server": {"id": "c" * 32, "name": "old"}, "address": "http://old.test"},
    )

    assert response.status_code == 409
    assert response.json()["code"] == "link-unsupported"
    assert response.json()["detail"] == "old runs a Waypoint that knows no links"


async def test_the_keys_show_in_no_log_event_answer_or_error(
    network: Network,
    alpha: Server,
    beta: Server,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    keys = [key_of(alpha, beta), key_of(beta, alpha)]
    answers: list[str] = []

    async def ask(
        server: Server, method: str, path: str, token: str, **kwargs: Any
    ) -> httpx.Response:
        response = await server.request(method, path, token, **kwargs)
        answers.append(f"{response.headers} {response.text}")
        return response

    def message(text: str) -> dict[str, str]:
        return {
            "message_id": uuid.uuid4().hex,
            "text": text,
            "sender_session_id": "a1",
        }

    path = "/api/linked/beta/sessions/b1/messages"
    await ask(alpha, "GET", "/api/links", "cli")
    await ask(alpha, "GET", "/api/linked/beta/sessions", "cli")
    await ask(alpha, "GET", "/api/linked/beta/sessions/b1/events", "cli")
    sent = await ask(alpha, "POST", path, "cli", json=message("hello"))
    assert PeerOutcome.model_validate(sent.json()).send == "delivered"
    beta.context.runtime.set_focus("b1", True)
    await ask(alpha, "POST", path, "cli", json=message("held"))
    await ask(beta, "GET", "/api/sessions/b1/held-messages", "app")
    await ask(beta, "GET", "/api/sessions/b1/events", "app")
    # Failures of each kind.
    network.away.add(beta.host)
    await ask(alpha, "POST", path, "cli", json=message("away"))
    network.away.clear()
    network.lose[(beta.host, "POST", "/api/peer/sessions/b1/messages")] = "before"
    await ask(alpha, "POST", path, "cli", json=message("lost"))
    network.lose.clear()
    beta.context.runtime.set_focus("b1", False)
    beta.agent.fail = RuntimeError("the agent broke")
    await ask(alpha, "POST", path, "cli", json=message("broken"))
    await ask(alpha, "POST", "/api/links/check", "app")
    await ask(alpha, "POST", "/api/links", "app", json={"key": keys[0]})
    await ask(alpha, "DELETE", f"/api/links/{beta.id}", "app")
    await ask(beta, "GET", "/api/links", "app")
    assert (await views(alpha)) == {}

    events = [
        event.model_dump_json()
        for server, session in ((alpha, "a1"), (beta, "b1"))
        for event in server.context.storage.list_events(session)
    ]
    logs = [record.getMessage() for record in caplog.records]
    assert any("/api/peer/sessions" in line for line in logs)
    for key in keys:
        for where, texts in (("log", logs), ("event", events), ("answer", answers)):
            assert not [text for text in texts if key in text], where
    # Outside the header that carries it, a key travels once: to be stored.
    for request in network.sent:
        assert "wpl_" not in str(request.url)
        if request.content and b"wpl_" in request.content:
            assert request.url.path == "/api/peer/link"
            assert json.loads(request.content)["back"]["key"] in keys
