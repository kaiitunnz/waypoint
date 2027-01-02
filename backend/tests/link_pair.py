"""Servers in one process that reach each other through their real routes, for the
link tests. A server can be taken away, and one answer of one can be lost."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from waypoint.api import create_app
from waypoint.schemas import (
    SessionRecord,
    SessionSource,
    SessionStatus,
    TokenKind,
)
from waypoint.settings import Settings
from waypoint.transports import InputNotSubmittedError


class Network:
    def __init__(self) -> None:
        self.servers: dict[str, Server] = {}
        self.away: set[str] = set()
        # Hosts whose certificate is not trusted.
        self.untrusted: set[str] = set()
        # Hosts that take a request and answer only once ``released`` is set.
        self.hang: set[str] = set()
        self.released = asyncio.Event()
        # (host, method, path) -> "before" or "after": the request is lost on its
        # way there, or its answer on the way back.
        self.lose: dict[tuple[str, str, str], str] = {}
        self.sent: list[httpx.Request] = []

    def transport(self) -> httpx.AsyncBaseTransport:
        network = self

        class Transport(httpx.AsyncBaseTransport):
            async def handle_async_request(
                self, request: httpx.Request
            ) -> httpx.Response:
                host = request.url.host
                network.sent.append(request)
                if host in network.away or host not in network.servers:
                    raise httpx.ConnectError("refused", request=request)
                if host in network.untrusted:
                    raise httpx.ConnectError(
                        "[SSL: CERTIFICATE_VERIFY_FAILED]", request=request
                    )
                if host in network.hang:
                    await network.released.wait()
                lost = network.lose.get((host, request.method, request.url.path))
                if lost == "before":
                    raise httpx.ReadTimeout("no answer", request=request)
                app = network.servers[host].app
                # A server that breaks answers 500, as one under uvicorn does.
                inside = httpx.ASGITransport(app=app, raise_app_exceptions=False)
                response = await inside.handle_async_request(request)
                if lost == "after":
                    raise httpx.ReadTimeout("no answer", request=request)
                return response

        return Transport()


class FakeAgent:
    """Stands for every session's transport, counting what is handed over."""

    is_structured = False
    handed: list[tuple[str, str]]

    def __init__(self) -> None:
        self.handed = []
        # Raised by the next handover, after it is counted or instead of it.
        self.fail: Exception | None = None
        self.on_handover: Callable[[], Any] | None = None

    async def input_blocked(self, session: SessionRecord) -> bool:
        return False

    async def input_reaches_agent(self, session: SessionRecord) -> bool:
        return True

    def has_pending_approval(self, session: SessionRecord) -> bool:
        return False

    async def holds_unsubmitted_input(self, session: SessionRecord) -> bool:
        return False

    async def ready_for_input(self, session: SessionRecord) -> bool:
        return True

    async def send_input(
        self, session: SessionRecord, text: str, attachments: Any = None
    ) -> None:
        if isinstance(self.fail, InputNotSubmittedError):
            raise self.fail
        self.handed.append((session.id, text))
        if self.on_handover is not None:
            self.on_handover()
        if self.fail is not None:
            raise self.fail


class Server:
    def __init__(self, network: Network, name: str, data_dir: Path) -> None:
        self.network = network
        self.name = name
        self.host = f"{name}.test"
        self.url = f"http://{self.host}"
        self.data_dir = data_dir
        self.agent = FakeAgent()
        self.start()
        self.context.storage.rename_server(name)
        network.servers[self.host] = self

    def start(self) -> None:
        """Start over the same data, as a restart does."""
        self.app = create_app(Settings(data_dir=self.data_dir))
        self.context = self.app.state.context
        self.context.links.client.transport = self.network.transport()
        runtime = self.context.runtime
        runtime.transport_for = lambda session: self.agent
        self.app_token = self.context.tokens.issue().token
        self.cli_token = self.context.tokens.issue(TokenKind.CLI).token

    @property
    def id(self) -> str:
        return self.context.storage.server_identity().id

    @property
    def ref(self) -> dict[str, str]:
        identity = self.context.storage.server_identity()
        return {"id": identity.id, "name": identity.name}

    async def request(
        self, method: str, path: str, token: str | None = "app", **kwargs: Any
    ) -> httpx.Response:
        """A request to this server, with the app's token unless told otherwise."""
        headers = kwargs.pop("headers", {})
        match token:
            case "app":
                headers["Authorization"] = f"Bearer {self.app_token}"
            case "cli":
                headers["Authorization"] = f"Bearer {self.cli_token}"
            case str():
                headers["Authorization"] = f"Bearer {token}"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url=self.url
        ) as client:
            return await client.request(method, path, headers=headers, **kwargs)

    def session(
        self,
        session_id: str,
        source: SessionSource = SessionSource.MANAGED,
        status: SessionStatus = SessionStatus.IDLE,
        title: str = "Work",
    ) -> SessionRecord:
        folder = self.context.settings.sessions_dir / session_id
        folder.mkdir(parents=True, exist_ok=True)
        now = datetime.now(UTC)
        return self.context.storage.create_session(
            SessionRecord(
                id=session_id,
                backend="codex",
                source=source,
                transport="codex_app_server",
                title=title,
                cwd="/tmp/project",
                status=status,
                created_at=now,
                updated_at=now,
                last_event_at=now,
                raw_log_path=str(folder / "raw.log"),
                structured_log_path=str(folder / "events.jsonl"),
            )
        )


async def invite(
    reached: Server, caller: Server, read: bool = True, reopen: bool = True
) -> str:
    response = await reached.request(
        "POST",
        "/api/links/invites",
        json={"server": caller.ref, "read": read, "reopen": reopen},
    )
    assert response.status_code == 200, response.text
    return response.json()["key"]


async def link(
    coordinator: Server,
    other: Server,
    both: bool = True,
    read: bool = True,
    reopen: bool = True,
) -> httpx.Response:
    """Link as the app does: ``coordinator`` gets the way to ``other``, and with
    ``both`` the other way too."""
    key = await invite(other, coordinator, read, reopen)
    return await coordinator.request(
        "POST",
        "/api/links",
        json={
            "server": other.ref,
            "address": other.url,
            "key": key,
            "back": coordinator.url if both else None,
            "read": read,
            "reopen": reopen,
        },
    )


async def views(server: Server) -> dict[str, dict[str, Any]]:
    response = await server.request("GET", "/api/links")
    assert response.status_code == 200, response.text
    return {link["name"]: link for link in response.json()["links"]}
