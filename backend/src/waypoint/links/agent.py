"""An agent's calls to a linked server, made by its own server.

The reached server decides what is allowed and whether a message is new. This side
finds the link by name, and says truthfully whether a message can have arrived."""

from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from fastapi import HTTPException, status
from pydantic import ValidationError

from waypoint.links.client import (
    READ_TIMEOUT_SECONDS,
    SEND_TIMEOUT_SECONDS,
    NoAnswer,
    PeerError,
    Refused,
)
from waypoint.links.delivery import Chains
from waypoint.links.records import Link
from waypoint.links.service import LinkService, refuse
from waypoint.links.wire import LinkedSendRequest, PeerMessageRequest
from waypoint.schemas import PeerOutcome, PeerSend
from waypoint.storage import Storage

# The shortest part of a server id that names a server.
_MIN_ID_PREFIX = 8


class LinkedCalls:
    def __init__(self, storage: Storage, service: LinkService, chains: Chains) -> None:
        self._storage = storage
        self._service = service
        self._chains = chains

    def resolve(self, server: str) -> Link:
        """The link an agent reaches ``server``, a name or an id, by."""
        me = self._service.me()
        links = self._storage.links.all()
        folded = server.casefold()
        matches = [link for link in links if link.name.casefold() == folded]
        if not matches and len(server) >= _MIN_ID_PREFIX:
            matches = [link for link in links if link.server_id.startswith(server)]
        if not matches:
            if folded == me.name.casefold() or server == me.id:
                raise refuse(
                    "That is this server: use the session id alone", "link-self"
                )
            raise refuse(
                f"No linked server is called {server}",
                "link-unknown-server",
                status.HTTP_404_NOT_FOUND,
            )
        if len(matches) > 1:
            ids = ", ".join(link.server_id for link in matches)
            raise refuse(
                f"Several linked servers are called {server}: use an id ({ids})",
                "link-name-taken",
            )
        (link,) = matches
        if link.outgoing is None:
            if link.ended_at is not None:
                raise refuse(f"{link.name} ended this link", "link-ended")
            raise refuse(f"The link gives no way to {link.name}", "link-no-way")
        return link

    async def sessions(self, server: str) -> Any:
        link = self.resolve(server)
        return await self._read(link, "/api/peer/sessions")

    async def session(self, server: str, session_id: str) -> Any:
        link = self.resolve(server)
        return await self._read(link, f"/api/peer/sessions/{_path(session_id)}")

    async def events(
        self,
        server: str,
        session_id: str,
        messages: int | None,
        before_sequence: int | None,
    ) -> Any:
        link = self.resolve(server)
        params = {
            key: value
            for key, value in (
                ("messages", messages),
                ("before_sequence", before_sequence),
            )
            if value is not None
        }
        return await self._read(
            link, f"/api/peer/sessions/{_path(session_id)}/events", params
        )

    async def send(
        self, server: str, session_id: str, request: LinkedSendRequest
    ) -> PeerOutcome:
        link = self.resolve(server)
        title = None
        if request.sender_session_id is not None:
            sender = self._storage.get_session(request.sender_session_id)
            if sender is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="the sending session is not one of this server's",
                )
            title = sender.title
            # Before the call, as the answer can arrive while it is out.
            self._chains.note(
                sender.id, link.server_id, session_id, "out", datetime.now(UTC)
            )
        body = PeerMessageRequest(
            message_id=request.message_id,
            text=request.text,
            sender_session_id=request.sender_session_id,
            sender_title=title,
            reply=request.reply,
        )
        try:
            answer = await self._call(
                link,
                "POST",
                f"/api/peer/sessions/{_path(session_id)}/messages",
                json=body.model_dump(mode="json"),
                timeout=SEND_TIMEOUT_SECONDS,
            )
            return PeerOutcome.model_validate(answer)
        except (NoAnswer, ValidationError):
            return PeerOutcome(send=PeerSend.UNKNOWN)

    async def _read(
        self, link: Link, path: str, params: dict[str, Any] | None = None
    ) -> Any:
        try:
            return await self._call(link, "GET", path, params=params)
        except NoAnswer:
            raise refuse(f"{link.name} did not answer", "link-unreachable") from None

    async def _call(
        self,
        link: Link,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, Any] | None = None,
        timeout: float = READ_TIMEOUT_SECONDS,
    ) -> Any:
        """What ``link``'s server answers. ``NoAnswer`` passes through, as only the
        caller knows what an answer that never came means."""
        way = link.outgoing
        assert way is not None
        try:
            answer = await self._service.client.call(
                way.address,
                link.server_id,
                way.key,
                method,
                path,
                json=json,
                params=params,
                timeout=timeout,
            )
        except NoAnswer:
            raise
        except PeerError as exc:
            if isinstance(exc, Refused) and exc.code == "link-ended":
                self._service.forget_outgoing(link.server_id, way.key)
            raise self._service.refusal(exc, link.name, way.address) from None
        self._storage.links.used_outgoing(link.server_id, datetime.now(UTC))
        self._service.follow_name(link.server_id, answer.name)
        return answer.body


def _path(session_id: str) -> str:
    return quote(session_id, safe="")
