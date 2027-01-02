"""The calls one server makes to another.

A key is sent only to an address that has just answered the expected server id,
never through a redirect or a proxy. No log or error holds a key. Of what the other
server says, only a refusal's sentence is passed on, cleaned and cut, and none of
it is logged.
"""

import ssl
from collections.abc import Callable
from typing import Any, NamedTuple
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr

from waypoint.links.wire import LINKS_HEALTH_KEY, SERVER_NAME_HEADER
from waypoint.server_identity import SERVER_ID_HEALTH_KEY

CONNECT_TIMEOUT_SECONDS = 5.0
READ_TIMEOUT_SECONDS = 30.0
# A send waits for the other server to hand the message to its agent.
SEND_TIMEOUT_SECONDS = 60.0
# A server checking the way back must answer well before its caller gives up.
BACK_CHECK_TIMEOUT_SECONDS = 8.0
# Telling a server of an ending, which holds the link's lock meanwhile.
TELL_TIMEOUT_SECONDS = 8.0
# The longest refusal of another server that is passed on.
_MAX_DETAIL_CHARS = 300


class PeerError(Exception):
    """A call to another server that did not answer as asked."""


class Unreachable(PeerError):
    """Nothing was sent: the address could not be connected to."""

    def __init__(self, untrusted_certificate: bool = False) -> None:
        super().__init__("unreachable")
        self.untrusted_certificate = untrusted_certificate


class NoAnswer(PeerError):
    """The request may have arrived."""


class WrongServer(PeerError):
    """The address answers as another server, or as no Waypoint server."""


class Unsupported(PeerError):
    """The server there knows no links."""


class Refused(PeerError):
    def __init__(self, status: int, detail: str, code: str | None = None) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.code = code


class PeerAnswer(NamedTuple):
    body: Any
    # The name the other server gave itself.
    name: str | None


def normalize_address(address: str) -> str:
    """``address`` as a link stores it: http or https, a host and maybe a port."""
    parts = urlsplit(address.strip())
    try:
        _ = parts.port  # Raises for a port that is no number.
    except ValueError:
        raise ValueError("the address has no valid port") from None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise ValueError("an address starts with http:// or https://")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("an address holds only a host and a port")
    if parts.path not in ("", "/"):
        raise ValueError("an address has no path")
    return f"{parts.scheme.lower()}://{parts.netloc}"


class PeerClient:
    def __init__(self, own_name: Callable[[], str]) -> None:
        self._own_name = own_name
        self._client: httpx.AsyncClient | None = None
        # Set to carry the calls some other way than over the network.
        self.transport: httpx.AsyncBaseTransport | None = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                # Reads the system's trust store, so ``SSL_CERT_FILE`` works.
                verify=ssl.create_default_context(),
                trust_env=False,
                follow_redirects=False,
                transport=self.transport,
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def expect(
        self, address: str, server_id: str, timeout: float = READ_TIMEOUT_SECONDS
    ) -> None:
        """Raise unless ``address`` answers as ``server_id``, a server with links."""
        try:
            response = await self._send("GET", f"{address}/health", timeout)
        except NoAnswer:
            raise Unreachable() from None
        try:
            health = response.json()
            answered = health[SERVER_ID_HEALTH_KEY]
        except (ValueError, KeyError, TypeError):
            raise WrongServer() from None
        if response.status_code != httpx.codes.OK or answered != server_id:
            raise WrongServer()
        if not health.get(LINKS_HEALTH_KEY):
            raise Unsupported()

    async def call(
        self,
        address: str,
        server_id: str,
        key: SecretStr,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, Any] | None = None,
        timeout: float = READ_TIMEOUT_SECONDS,
    ) -> PeerAnswer:
        await self.expect(address, server_id, timeout)
        response = await self._send(
            method,
            f"{address}{path}",
            timeout,
            headers={
                "Authorization": f"Bearer {key.get_secret_value()}",
                SERVER_NAME_HEADER: self._own_name(),
            },
            json=json,
            params=params,
        )
        status = response.status_code
        if 200 <= status < 300:
            try:
                body = response.json() if response.content else None
            except ValueError:
                raise NoAnswer() from None
            return PeerAnswer(body, response.headers.get(SERVER_NAME_HEADER))
        if 400 <= status < 500:
            raise _refusal(response)
        raise NoAnswer()

    async def _send(
        self, method: str, url: str, timeout: float, **kwargs: Any
    ) -> httpx.Response:
        try:
            return await self._http().request(
                method,
                url,
                timeout=httpx.Timeout(timeout, connect=CONNECT_TIMEOUT_SECONDS),
                **kwargs,
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            raise Unreachable("CERTIFICATE_VERIFY_FAILED" in str(exc)) from None
        except (httpx.HTTPError, httpx.InvalidURL):
            raise NoAnswer() from None


def _refusal(response: httpx.Response) -> Refused:
    detail, code = None, None
    try:
        body = response.json()
        detail, code = body.get("detail"), body.get("code")
    except (ValueError, AttributeError):
        pass
    if not isinstance(detail, str):
        detail = f"refused with status {response.status_code}"
    detail = "".join(c for c in detail if c.isprintable())[:_MAX_DETAIL_CHARS]
    return Refused(
        response.status_code, detail, code if isinstance(code, str) else None
    )
