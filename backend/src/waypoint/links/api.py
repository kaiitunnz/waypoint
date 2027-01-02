"""The routes of links.

``/api/peer`` is what a linked server calls, with its key alone. ``/api/links`` is
what the app manages links with, which the CLI's token can only read.
``/api/linked`` is what this server's agents reach a linked server through. No
other route takes a link's key."""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Query, Response, status
from fastapi.responses import JSONResponse

from waypoint.auth import TokenStore, require_app_token, require_token
from waypoint.links.agent import LinkedCalls
from waypoint.links.delivery import PeerDelivery
from waypoint.links.records import Link
from waypoint.links.service import LinkService, PeerCaller, refuse
from waypoint.links.visibility import linked_session, visible_to_links
from waypoint.links.wire import (
    SERVER_NAME_HEADER,
    EndedWays,
    InviteRequest,
    InviteResponse,
    LinkedSendRequest,
    LinkRequest,
    LinksResponse,
    LinkUpdateRequest,
    LinkView,
    PeerLinkInfo,
    PeerMessageRequest,
    PeerSession,
    ProbeRequest,
    Revocation,
    SessionId,
    TakeUpRequest,
)
from waypoint.offload import run_read
from waypoint.runtime import SessionRuntime
from waypoint.schemas import PeerOutcome, SessionRecord

APP_ONLY = "Links are made, changed and removed in the app"


def link_routes(
    runtime: SessionRuntime,
    tokens: TokenStore,
    service: LinkService,
    delivery: PeerDelivery,
) -> APIRouter:
    router = APIRouter()
    calls = LinkedCalls(runtime.storage, service, delivery.chains)

    def signed_in(authorization: Annotated[str | None, Header()] = None) -> str:
        return require_token(authorization, tokens)

    def app_signed_in(authorization: Annotated[str | None, Header()] = None) -> str:
        return require_app_token(authorization, tokens, APP_ONLY)

    # On the event loop, as every change to a link is, so that one cannot land in
    # the middle of another.
    async def peer(
        response: Response,
        authorization: Annotated[str | None, Header()] = None,
        name: Annotated[str | None, Header(alias=SERVER_NAME_HEADER)] = None,
    ) -> PeerCaller:
        caller = service.authenticate(authorization)
        if caller.link is not None:
            service.follow_name(caller.server_id, name)
            # Read again, so that what follows says the name just taken.
            caller = service.authenticate(authorization)
        response.headers[SERVER_NAME_HEADER] = service.me().name
        return caller

    async def linked(caller: Annotated[PeerCaller, Depends(peer)]) -> Link:
        return await service.require_link(caller)

    App = Annotated[str, Depends(app_signed_in)]
    Signed = Annotated[str, Depends(signed_in)]
    Caller = Annotated[PeerCaller, Depends(peer)]
    Linked = Annotated[Link, Depends(linked)]

    # What a linked server calls.

    @router.get("/api/peer/link", response_model=PeerLinkInfo)
    async def peer_link(caller: Caller) -> PeerLinkInfo:
        return service.link_info(caller)

    @router.post("/api/peer/link", response_model=PeerLinkInfo)
    async def take_up(request: TakeUpRequest, caller: Caller) -> PeerLinkInfo:
        return await service.take_up(caller, request)

    @router.delete("/api/peer/link", status_code=status.HTTP_204_NO_CONTENT)
    async def ended_by_peer(ways: EndedWays, caller: Caller) -> None:
        await service.ended_by_peer(caller, ways)

    @router.delete("/api/peer/link/invite", response_model=Revocation)
    async def revoke_invite(caller: Caller) -> Revocation:
        return service.revoke_invite(caller)

    @router.get("/api/peer/sessions")
    async def peer_sessions(_: Linked) -> Any:
        def read() -> dict[str, Any]:
            return {
                "sessions": [
                    _projection(session)
                    for session in runtime.storage.iter_sessions()
                    if visible_to_links(session)
                ]
            }

        return await run_read(lambda: JSONResponse(read()))

    @router.get("/api/peer/sessions/{session_id}")
    async def peer_session(session_id: SessionId, _: Linked) -> Any:
        return {"session": _projection(linked_session(runtime.storage, session_id))}

    @router.get("/api/peer/sessions/{session_id}/events")
    async def peer_events(
        session_id: SessionId,
        link: Linked,
        messages: Annotated[int | None, Query(ge=1)] = None,
        before_sequence: Annotated[int | None, Query(ge=0)] = None,
    ) -> Any:
        if link.incoming is None or not link.incoming.read:
            raise refuse(
                "This link does not let you read conversations",
                "link-read-off",
                status.HTTP_403_FORBIDDEN,
            )
        linked_session(runtime.storage, session_id)
        limit = runtime.settings.chat_page_messages
        page = await runtime.session_events_page(
            session_id,
            message_limit=limit if messages is None else min(messages, limit),
            before_sequence=before_sequence,
        )
        page = await runtime.served_events.serve_page(session_id, page)
        return await run_read(lambda: JSONResponse(page.model_dump(mode="json")))

    @router.post("/api/peer/sessions/{session_id}/messages", response_model=PeerOutcome)
    async def peer_message(
        session_id: SessionId, request: PeerMessageRequest, link: Linked
    ) -> PeerOutcome:
        return await delivery.receive(link, session_id, request)

    # What the app manages links with.

    def links_response() -> LinksResponse:
        return LinksResponse(server=service.me(), links=service.views())

    @router.get("/api/links", response_model=LinksResponse)
    async def list_links(_: Signed) -> LinksResponse:
        return links_response()

    @router.post("/api/links/probe", status_code=status.HTTP_204_NO_CONTENT)
    async def probe(request: ProbeRequest, _: App) -> None:
        await service.probe(request.server, request.address)

    @router.post("/api/links/invites", response_model=InviteResponse)
    async def invite(request: InviteRequest, _: App) -> InviteResponse:
        return InviteResponse(key=service.invite(request.server, request.read))

    @router.post("/api/links/check", response_model=LinksResponse)
    async def check(_: App) -> LinksResponse:
        await service.check()
        return links_response()

    @router.post("/api/links", response_model=LinkView)
    async def make_link(request: LinkRequest, _: App) -> LinkView:
        return await service.link(request)

    @router.patch("/api/links/{server_id}", response_model=LinkView)
    async def change_link(
        server_id: str, request: LinkUpdateRequest, _: App
    ) -> LinkView:
        return await service.update(server_id, request)

    @router.delete("/api/links/{server_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def remove_link(
        server_id: str,
        _: App,
        way: Annotated[Literal["in", "out", "both"], Query()] = "both",
    ) -> None:
        await service.remove(server_id, way)

    # What this server's agents reach a linked server through.

    @router.get("/api/linked/{server}/sessions")
    async def linked_sessions(server: str, _: Signed) -> Any:
        return await calls.sessions(server)

    @router.get("/api/linked/{server}/sessions/{session_id}")
    async def linked_server_session(
        server: str, session_id: SessionId, _: Signed
    ) -> Any:
        return await calls.session(server, session_id)

    @router.get("/api/linked/{server}/sessions/{session_id}/events")
    async def linked_events(
        server: str,
        session_id: SessionId,
        _: Signed,
        messages: Annotated[int | None, Query(ge=1)] = None,
        before_sequence: Annotated[int | None, Query(ge=0)] = None,
    ) -> Any:
        return await calls.events(server, session_id, messages, before_sequence)

    @router.post(
        "/api/linked/{server}/sessions/{session_id}/messages",
        response_model=PeerOutcome,
    )
    async def linked_message(
        server: str, session_id: SessionId, request: LinkedSendRequest, _: Signed
    ) -> PeerOutcome:
        return await calls.send(server, session_id, request)

    return router


def _projection(session: SessionRecord) -> dict[str, Any]:
    return PeerSession(
        id=session.id,
        title=session.title,
        backend=session.backend,
        transport=session.transport,
        status=session.status,
        cwd=session.cwd,
        repo_name=session.repo_name,
        branch=session.branch,
        model=session.fallback_model or session.resolved_model or session.model,
        created_at=session.created_at,
        updated_at=session.updated_at,
        last_event_at=session.last_event_at,
        focus=session.focus,
        spawner_session_id=session.spawner_session_id,
        tags=session.tags,
    ).model_dump(mode="json")
