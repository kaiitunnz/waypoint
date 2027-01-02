"""Making, changing and ending this server's links, and the side of each that
another server calls.

A linking is coordinated by the server that gets the way it makes first. Each side
commits what it has in one transaction, and a linking whose answer was lost is
settled by revoking the key, so that no half of a link stays unseen."""

import asyncio
import logging
from collections import defaultdict
from collections.abc import Coroutine
from datetime import UTC, datetime
from typing import Any, NamedTuple, get_args

from fastapi import HTTPException, status
from pydantic import SecretStr, ValidationError

from waypoint.asyncio_tasks import cancel_and_wait
from waypoint.auth import parse_bearer_token
from waypoint.held import HeldQueue
from waypoint.links.client import (
    BACK_CHECK_TIMEOUT_SECONDS,
    TELL_TIMEOUT_SECONDS,
    NoAnswer,
    PeerAnswer,
    PeerClient,
    PeerError,
    Refused,
    Unreachable,
    Unsupported,
    WrongServer,
    normalize_address,
)
from waypoint.links.limits import INVITE_TTL, RETRY_SECONDS
from waypoint.links.records import (
    Attempt,
    Grants,
    Incoming,
    Invite,
    Link,
    Outgoing,
    PendingEnd,
)
from waypoint.links.store import KEY_PREFIX, hash_key, new_key
from waypoint.links.wire import (
    EndedWays,
    IncomingView,
    LinkRequest,
    LinkUpdateRequest,
    LinkView,
    OutgoingView,
    PeerLinkInfo,
    PeerWay,
    Revocation,
    ServerRef,
    TakeUpRequest,
)
from waypoint.refusals import RefusalCode, RefusalError
from waypoint.server_identity import SERVER_NAME_RULE, is_server_name
from waypoint.storage import Storage

log = logging.getLogger("waypoint.links")

LINK_PATH = "/api/peer/link"
INVITE_PATH = "/api/peer/link/invite"
# How long a removal waits for the other server to hear before it answers.
TELL_WAIT_SECONDS = 2.0


def refuse(
    detail: str, code: RefusalCode, status_code: int = status.HTTP_409_CONFLICT
) -> RefusalError:
    return RefusalError(status_code, detail, code)


class PeerCaller(NamedTuple):
    """Who a key presented to this server belongs to."""

    server_id: str
    key_hash: str
    # Set where the key is a link's; None for one not yet taken up.
    link: Link | None
    invite: Invite | None


class LinkService:
    def __init__(self, storage: Storage, held: HeldQueue) -> None:
        self._storage = storage
        self._store = storage.links
        self._held = held
        self.client = PeerClient(lambda: self.me().name)
        # One change at a time per linked server.
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._tasks: set[asyncio.Task[Any]] = set()
        self._retries: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._store.purge_invites(datetime.now(UTC))
        if self._open():
            self._kick_retries(delay=0)

    async def stop(self) -> None:
        retries = [self._retries] if self._retries is not None else []
        await cancel_and_wait(*retries, *self._tasks)
        await self.client.close()

    def me(self) -> ServerRef:
        identity = self._storage.server_identity()
        return ServerRef(id=identity.id, name=identity.name)

    def views(self) -> list[LinkView]:
        links = {link.server_id: link for link in self._store.all()}
        attempts = {attempt.server_id: attempt for attempt in self._store.attempts()}
        ends = {end.server_id: end for end in self._store.ends()}
        # A removed row the human took off the list.
        listed = links.keys() | attempts.keys()
        listed |= {id for id, end in ends.items() if not end.hidden}
        waiting = self._storage.held_counts_by_server()
        views = []
        for server_id in listed:
            link = links.get(server_id)
            attempt = attempts.get(server_id)
            end = ends.get(server_id)
            name = (link or attempt or end).name  # type: ignore[union-attr]
            views.append(
                LinkView(
                    server_id=server_id,
                    name=name,
                    outgoing=_outgoing_view(link),
                    incoming=_incoming_view(link),
                    ended_at=link.ended_at if link else None,
                    unfinished=attempt is not None,
                    unheard=end is not None,
                    waiting=waiting.get(server_id, 0),
                )
            )
        return sorted(views, key=lambda view: (view.name.casefold(), view.server_id))

    def view(self, server_id: str) -> LinkView:
        for view in self.views():
            if view.server_id == server_id:
                return view
        raise _unknown_link()

    # Making and changing links, from the app.

    async def probe(self, server: ServerRef, address: str) -> None:
        self._require_linkable(server)
        address = _address(address)
        try:
            await self.client.expect(address, server.id)
        except PeerError as exc:
            raise self.refusal(exc, server.name, address) from None

    def invite(self, server: ServerRef, grants: Grants) -> str:
        """Mint a key for ``server`` to take up."""
        self._require_linkable(server)
        self._require_free(server.id)
        key = new_key()
        now = datetime.now(UTC)
        with self._store.transaction():
            self._store.purge_invites(now)
            self._mint(server, key, grants, now)
        return key

    async def link(self, request: LinkRequest) -> LinkView:
        self._require_linkable(request.server)
        self._require_free(request.server.id)
        address = _address(request.address)
        back = None if request.back is None else _address(request.back)
        # A caller that goes away must not stop a linking halfway.
        await self._shielded(self._link(request, address, back))
        return self.view(request.server.id)

    async def _link(self, request: LinkRequest, address: str, back: str | None) -> None:
        peer_id = request.server.id
        async with self._locks[peer_id]:
            try:
                answer = await self.client.call(
                    address, peer_id, request.key, "GET", LINK_PATH
                )
            except PeerError as exc:
                raise self.refusal(exc, request.server.name, address) from None
            name = _heard_name(answer) or request.server.name
            peer = ServerRef(id=peer_id, name=name)
            self._require_linkable(peer)
            key = None if back is None else new_key()
            now = datetime.now(UTC)
            with self._store.transaction():
                if key is not None:
                    self._mint(peer, key, request, now)
                self._store.save_attempt(
                    Attempt(
                        server_id=peer_id,
                        name=name,
                        address=address,
                        key=request.key,
                        invite_hash=None if key is None else hash_key(key),
                        since=now,
                    )
                )
            self._kick_retries()
            take_up = TakeUpRequest(
                server=self.me(),
                back=None if key is None else PeerWay(address=back, key=key),
            )
            try:
                answer = await self.client.call(
                    address,
                    peer_id,
                    request.key,
                    "POST",
                    LINK_PATH,
                    json=_with_keys(take_up),
                )
                info = PeerLinkInfo.model_validate(answer.body)
            except (NoAnswer, ValidationError):
                raise refuse(
                    f"{name} did not answer, so the link is not finished",
                    "link-unfinished",
                ) from None
            except PeerError as exc:
                self._drop_attempt(peer_id)
                raise self.refusal(exc, name, address) from None
            self._finish(peer_id, info)

    async def update(self, server_id: str, request: LinkUpdateRequest) -> LinkView:
        async with self._locks[server_id]:
            link = self._require(server_id)
            granted = request.model_dump(include=set(Grants.model_fields), exclude_none=True)
            if granted and link.incoming is None:
                raise refuse(f"{link.name} has no way here", "link-no-way")
            if request.address is not None:
                if link.outgoing is None:
                    raise refuse(f"There is no way to {link.name}", "link-no-way")
                address = _address(request.address)
                try:
                    answer = await self.client.call(
                        address, server_id, link.outgoing.key, "GET", LINK_PATH
                    )
                    info = PeerLinkInfo.model_validate(answer.body)
                except ValidationError:
                    raise refuse(
                        f"{link.name} did not answer", "link-unreachable"
                    ) from None
                except PeerError as exc:
                    raise self.refusal(exc, link.name, address) from None
                link = self._require(server_id)
                if link.outgoing is not None:
                    link.outgoing = link.outgoing.model_copy(
                        update={"address": address, **_grants(info)}
                    )
            if granted and link.incoming is not None:
                link.incoming = link.incoming.model_copy(update=granted)
            self._store.save(link)
        return self.view(server_id)

    async def remove(self, server_id: str, way: str) -> None:
        """End the way ``out`` (to that server), the way ``in`` (from it), or
        ``both``: at once here, and told to the other server where it can be.

        What changes here takes no lock, as it awaits nothing: a call out to a
        server that hangs does not hold it up, and whatever holds the lock reads
        again before it writes."""
        ours, theirs = way in ("out", "both"), way in ("in", "both")
        link = self._store.get(server_id)
        attempt = self._store.attempt(server_id)
        end = self._store.end(server_id)
        if link is None and attempt is None:
            if end is None:
                raise _unknown_link()
            # Only the telling is left, which goes on out of sight.
            self._store.hide_end(server_id)
            return
        if way != "both" and (
            link is None or (link.outgoing if way == "out" else link.incoming) is None
        ):
            raise refuse("There is no such way to remove", "link-no-way")
        outgoing = link.outgoing if link else None
        incoming = link.incoming if link else None
        name = (link or attempt).name  # type: ignore[union-attr]
        # The key this server gave, or may have given, for the way back.
        given = incoming.key_hash if incoming else None
        if given is None and attempt is not None:
            given = attempt.invite_hash
        # What the other server is told, and the key and address to tell it with.
        tell_ours = ours and (outgoing is not None or attempt is not None)
        tell_theirs = theirs and given is not None
        teller = outgoing or attempt
        now = datetime.now(UTC)
        with self._store.transaction():
            if theirs:
                if given is not None:
                    self._store.remember_ended_key(given, server_id, now)
                self._store.delete_invites_for(server_id)
            if attempt is not None and (ours or way == "both"):
                self._drop_attempt(server_id)
            if link is not None:
                link.outgoing = None if ours else link.outgoing
                link.incoming = None if theirs else link.incoming
                if link.outgoing is None and link.incoming is None:
                    self._store.delete(server_id)
                else:
                    self._store.save(link)
            if teller is not None and (tell_ours or tell_theirs):
                self._store.save_end(
                    PendingEnd(
                        server_id=server_id,
                        name=name,
                        address=teller.address,
                        key=teller.key,
                        ours=tell_ours or bool(end and end.ours),
                        theirs=tell_theirs or bool(end and end.theirs),
                        since=now,
                    )
                )
        if theirs:
            await self._held.drop_from(server_id)
        if self._store.end(server_id) is not None:
            told = self._spawn(self._tell_in_turn(server_id))
            await asyncio.wait({told}, timeout=TELL_WAIT_SECONDS)

    async def check(self) -> list[LinkView]:
        """Settle what is unfinished, and ask each linked server what it allows and
        what it is called now."""
        server_ids = {link.server_id for link in self._store.all()} | self._open()
        await asyncio.gather(
            *(self._settle(server_id, refresh=True) for server_id in server_ids)
        )
        return self.views()

    # The side another server calls.

    def authenticate(self, authorization: str | None) -> PeerCaller:
        key = parse_bearer_token(authorization)
        if key is not None and key.startswith(KEY_PREFIX):
            hashed = hash_key(key)
            link = self._store.by_incoming_hash(hashed)
            if link is not None and link.incoming is not None:
                return PeerCaller(link.server_id, hashed, link, None)
            if invite := self._store.invite(hashed, datetime.now(UTC)):
                return PeerCaller(invite.server_id, hashed, None, invite)
            if self._store.is_ended_key(hashed):
                raise refuse(
                    "This link was ended", "link-ended", status.HTTP_401_UNAUTHORIZED
                )
        raise refuse(
            "This key opens nothing here",
            "link-refused",
            status.HTTP_401_UNAUTHORIZED,
        )

    async def require_link(self, caller: PeerCaller) -> Link:
        """The link ``caller`` calls over. A key not yet taken up here but used
        means the other server did take up ours: finish that linking first."""
        if caller.link is not None:
            self._store.used_incoming(caller.server_id, datetime.now(UTC))
            return caller.link
        attempt = self._store.attempt(caller.server_id)
        if attempt is not None and attempt.invite_hash == caller.key_hash:
            async with self._locks[caller.server_id]:
                await self._settle_attempt(caller.server_id)
            link = self._store.by_incoming_hash(caller.key_hash)
            if link is not None:
                return link
        raise refuse(
            "This key opens nothing here",
            "link-refused",
            status.HTTP_401_UNAUTHORIZED,
        )

    def link_info(self, caller: PeerCaller) -> PeerLinkInfo:
        if caller.link is not None and caller.link.incoming is not None:
            return PeerLinkInfo(server=self.me(), **_grants(caller.link.incoming))
        assert caller.invite is not None
        return PeerLinkInfo(server=self.me(), **_grants(caller.invite))

    async def take_up(self, caller: PeerCaller, request: TakeUpRequest) -> PeerLinkInfo:
        invite = caller.invite
        if invite is None or request.server.id != invite.server_id:
            raise refuse("This key is not one to take up", "link-refused")
        self._require_free(invite.server_id)
        await self._shielded(self._take_up(invite, request))
        return PeerLinkInfo(server=self.me(), **_grants(invite))

    async def _take_up(self, invite: Invite, request: TakeUpRequest) -> None:
        peer = request.server
        async with self._locks[peer.id]:
            self._require_linkable(peer)
            back = None
            if request.back is not None:
                address = _address(request.back.address)
                try:
                    answer = await self.client.call(
                        address,
                        peer.id,
                        request.back.key,
                        "GET",
                        LINK_PATH,
                        timeout=BACK_CHECK_TIMEOUT_SECONDS,
                    )
                    info = PeerLinkInfo.model_validate(answer.body)
                except ValidationError:
                    raise refuse(
                        f"{peer.name} did not answer", "link-unreachable"
                    ) from None
                except PeerError as exc:
                    raise self.refusal(exc, peer.name, address) from None
                back = Outgoing(
                    address=address,
                    key=request.back.key,
                    **_grants(info),
                    since=datetime.now(UTC),
                )
            now = datetime.now(UTC)
            with self._store.transaction():
                # The other server may have revoked it while the way back was checked.
                if self._store.invite(invite.key_hash, now) is None:
                    raise refuse("This key was withdrawn", "link-refused")
                self._store.delete_invite(invite.key_hash)
                link = self._store.get(peer.id) or Link(
                    server_id=peer.id, name=peer.name
                )
                link.name = peer.name
                link.incoming = Incoming(
                    key_hash=invite.key_hash, since=now, **_grants(invite)
                )
                link.outgoing = back or link.outgoing
                link.ended_at = None
                self._store.save(link)
                self._strike_end(peer.id, ours=back is not None, theirs=True)

    def revoke_invite(self, caller: PeerCaller) -> Revocation:
        if caller.invite is None:
            return Revocation(state="taken")
        self._store.delete_invite(caller.key_hash)
        return Revocation(state="revoked")

    async def ended_by_peer(self, caller: PeerCaller, ways: EndedWays) -> None:
        if caller.link is None:
            self._store.delete_invite(caller.key_hash)
            return
        server_id = caller.server_id
        async with self._locks[server_id]:
            link = self._store.get(server_id)
            incoming = link.incoming if link else None
            # A linking since has replaced the key this was sent with.
            if link is None or incoming is None or incoming.key_hash != caller.key_hash:
                return
            now = datetime.now(UTC)
            with self._store.transaction():
                if ways.mine:
                    self._store.remember_ended_key(caller.key_hash, server_id, now)
                    self._store.delete_invites_for(server_id)
                    link.incoming = None
                if ways.yours:
                    link.outgoing = None
                if link.incoming is None and link.outgoing is None:
                    link.ended_at = now
                self._store.save(link)
                # Nothing is left to tell it about the ways it ended itself.
                self._strike_end(server_id, ours=ways.yours, theirs=ways.mine)
        if ways.mine:
            await self._held.drop_from(server_id)

    # What both sides, and the agents' calls, go through.

    def follow_name(self, server_id: str, name: str | None) -> None:
        """Take the name a linked server gives itself, where it passes as one of
        this server's own would and no other link has it."""
        link = self._store.get(server_id)
        if (
            link is None
            or name is None
            or name == link.name
            or not is_server_name(name)
            or self._clashes(server_id, name)
        ):
            return
        self._store.rename(server_id, name)

    def forget_outgoing(self, server_id: str, key: SecretStr) -> None:
        """The other server ended the way ``key`` opens. A way made since stays."""
        link = self._store.get(server_id)
        if link is None or link.outgoing is None or link.outgoing.key != key:
            return
        link.outgoing = None
        if link.incoming is None:
            link.ended_at = datetime.now(UTC)
        self._store.save(link)
        self._strike_end(server_id, ours=True, theirs=False)

    def refusal(self, error: PeerError, name: str, address: str) -> HTTPException:
        """What to answer when a call to the server ``name`` failed."""
        own = self.me().name
        match error:
            case Unreachable(untrusted_certificate=True):
                return refuse(
                    f"{own} does not trust the certificate of {address}",
                    "link-unreachable",
                )
            case Unreachable():
                return refuse(
                    f"{own} cannot reach {name} at {address}", "link-unreachable"
                )
            case WrongServer():
                return refuse(f"{address} is not {name}", "link-wrong-server")
            case Unsupported():
                return refuse(
                    f"{name} runs a Waypoint that knows no links", "link-unsupported"
                )
            case Refused():
                code = error.code if error.code in get_args(RefusalCode) else None
                # A 401 would read as this server's own sign-in failing.
                if error.status == status.HTTP_401_UNAUTHORIZED:
                    return refuse(error.detail, code or "link-refused")  # type: ignore[arg-type]
                if code is None:
                    return HTTPException(status_code=error.status, detail=error.detail)
                return refuse(error.detail, code, error.status)  # type: ignore[arg-type]
            case _:
                return refuse(f"{name} did not answer", "link-unreachable")

    # Settling what is unfinished.

    def _open(self) -> set[str]:
        return {attempt.server_id for attempt in self._store.attempts()} | {
            end.server_id for end in self._store.ends()
        }

    def _kick_retries(self, delay: float = RETRY_SECONDS) -> None:
        if self._retries is None or self._retries.done():
            self._retries = asyncio.create_task(self._retry(delay), name="link-retries")

    async def _retry(self, delay: float) -> None:
        # Runs only while something is open.
        while True:
            await asyncio.sleep(delay)
            delay = RETRY_SECONDS
            for server_id in self._open():
                try:
                    await self._settle(server_id)
                except Exception:
                    log.exception("could not settle the link with %s", server_id)
            if not self._open():
                return

    async def _settle(self, server_id: str, refresh: bool = False) -> None:
        # Whoever holds the lock is changing this link now.
        if self._locks[server_id].locked():
            return
        async with self._locks[server_id]:
            await self._settle_attempt(server_id)
            await self._tell(server_id)
            if refresh:
                await self._refresh(server_id)

    async def _tell_in_turn(self, server_id: str) -> None:
        async with self._locks[server_id]:
            try:
                await self._tell(server_id)
            except Exception:
                log.exception("could not tell %s of an ending", server_id)

    async def _settle_attempt(self, server_id: str) -> None:
        """Revoke the key a linking left unanswered, or finish the linking where
        the other server had already taken it up."""
        attempt = self._store.attempt(server_id)
        if attempt is None:
            return
        try:
            answer = await self.client.call(
                attempt.address, server_id, attempt.key, "DELETE", INVITE_PATH
            )
            if Revocation.model_validate(answer.body).state == "revoked":
                self._drop_attempt(server_id)
                return
            answer = await self.client.call(
                attempt.address, server_id, attempt.key, "GET", LINK_PATH
            )
            info = PeerLinkInfo.model_validate(answer.body)
        except Refused as exc:
            # It knows the key no longer, so it holds nothing of this linking.
            if exc.status == status.HTTP_401_UNAUTHORIZED:
                self._drop_attempt(server_id)
            return
        except (PeerError, ValidationError):
            return
        self._finish(server_id, info)

    async def _tell(self, server_id: str) -> None:
        """Tell the other server of an ending it has not heard."""
        end = self._store.end(server_id)
        if end is None:
            return
        link = self._store.get(server_id)
        way = link.outgoing if link and link.outgoing else end
        try:
            await self.client.call(
                way.address,
                server_id,
                way.key,
                "DELETE",
                LINK_PATH,
                json=EndedWays(mine=end.ours, yours=end.theirs).model_dump(),
                timeout=TELL_TIMEOUT_SECONDS,
            )
        except Refused as exc:
            if exc.status != status.HTTP_401_UNAUTHORIZED:
                self._kick_retries()
                return
        except PeerError:
            self._kick_retries()
            return
        if self._store.end(server_id) == end:
            self._store.delete_end(server_id)

    async def _refresh(self, server_id: str) -> None:
        link = self._store.get(server_id)
        if link is None or link.outgoing is None:
            return
        try:
            answer = await self.client.call(
                link.outgoing.address, server_id, link.outgoing.key, "GET", LINK_PATH
            )
            info = PeerLinkInfo.model_validate(answer.body)
        except Refused as exc:
            if exc.code == "link-ended":
                self.forget_outgoing(server_id, link.outgoing.key)
            return
        except (PeerError, ValidationError):
            return
        self.follow_name(server_id, _heard_name(answer))
        link = self._store.get(server_id)
        if link is not None and link.outgoing is not None:
            link.outgoing = link.outgoing.model_copy(update=_grants(info))
            self._store.save(link)

    # The parts of a linking.

    def _mint(
        self, server: ServerRef, key: str, grants: Grants, now: datetime
    ) -> None:
        self._store.delete_invites_for(server.id)
        self._store.add_invite(
            Invite(
                key_hash=hash_key(key),
                server_id=server.id,
                name=server.name,
                **_grants(grants),
                expires_at=now + INVITE_TTL,
            )
        )

    def _finish(self, server_id: str, there: PeerLinkInfo) -> None:
        """Store what a linking this server coordinated made."""
        now = datetime.now(UTC)
        with self._store.transaction():
            attempt = self._store.attempt(server_id)
            if attempt is None:
                return
            link = self._store.get(server_id) or Link(
                server_id=server_id, name=attempt.name
            )
            link.name = attempt.name
            link.outgoing = Outgoing(
                address=attempt.address,
                key=attempt.key,
                since=now,
                **_grants(there),
            )
            back = attempt.invite_hash and self._store.invite(attempt.invite_hash, now)
            if back:
                link.incoming = Incoming(
                    key_hash=back.key_hash, since=now, **_grants(back)
                )
                self._store.delete_invite(back.key_hash)
            link.ended_at = None
            self._store.save(link)
            self._store.delete_attempt(server_id)
            self._strike_end(server_id, ours=True, theirs=bool(back))

    def _drop_attempt(self, server_id: str) -> None:
        with self._store.transaction():
            attempt = self._store.attempt(server_id)
            if attempt is not None and attempt.invite_hash is not None:
                self._store.delete_invite(attempt.invite_hash)
            self._store.delete_attempt(server_id)

    def _strike_end(self, server_id: str, ours: bool, theirs: bool) -> None:
        """Forget what no longer has to be told of an ending."""
        end = self._store.end(server_id)
        if end is None:
            return
        end.ours = end.ours and not ours
        end.theirs = end.theirs and not theirs
        if end.ours or end.theirs:
            self._store.save_end(end)
        else:
            self._store.delete_end(server_id)

    def _require(self, server_id: str) -> Link:
        link = self._store.get(server_id)
        if link is None:
            raise _unknown_link()
        return link

    def _clashes(self, server_id: str, name: str) -> bool:
        folded = name.casefold()
        return folded == self.me().name.casefold() or any(
            link.server_id != server_id and link.name.casefold() == folded
            for link in self._store.all()
        )

    def _require_linkable(self, server: ServerRef) -> None:
        if server.id == self.me().id:
            raise refuse("A server cannot be linked with itself", "link-self")
        if not is_server_name(server.name):
            raise refuse(SERVER_NAME_RULE, "link-name-taken")
        if self._clashes(server.id, server.name):
            raise refuse(
                f"{self.me().name} already knows a server called {server.name}. "
                "Rename one first",
                "link-name-taken",
            )

    def _require_free(self, server_id: str) -> None:
        """Refuse a second linking with a server while one is under way."""
        if self._locks[server_id].locked() or self._store.attempt(server_id):
            raise refuse("A link with that server is already being made", "link-busy")

    def _spawn[T](self, work: Coroutine[Any, Any, T]) -> "asyncio.Task[T]":
        """Run ``work`` on, whether or not the caller waits for it."""
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _shielded[T](self, work: Coroutine[Any, Any, T]) -> T:
        return await asyncio.shield(self._spawn(work))


def _unknown_link() -> RefusalError:
    return refuse(
        "There is no link with that server",
        "link-unknown-server",
        status.HTTP_404_NOT_FOUND,
    )


def _address(address: str) -> str:
    try:
        return normalize_address(address)
    except ValueError as exc:
        raise refuse(
            str(exc).capitalize(),
            "link-unreachable",
            status.HTTP_400_BAD_REQUEST,
        ) from None


def _heard_name(answer: PeerAnswer) -> str | None:
    name = answer.name
    return name if name is not None and is_server_name(name) else None


def _with_keys(request: TakeUpRequest) -> dict[str, Any]:
    """``request`` as it is sent, with the key it hands over in the clear."""
    body = request.model_dump(mode="json")
    if request.back is not None:
        body["back"]["key"] = request.back.key.get_secret_value()
    return body


def _grants(of: Grants) -> dict[str, bool]:
    """``of``'s grants alone, to hand to what carries them next."""
    return {"read": of.read, "reopen": of.reopen}


def _outgoing_view(link: Link | None) -> OutgoingView | None:
    if link is None or link.outgoing is None:
        return None
    way = link.outgoing
    return OutgoingView(
        address=way.address, since=way.since, used_at=way.used_at, **_grants(way)
    )


def _incoming_view(link: Link | None) -> IncomingView | None:
    if link is None or link.incoming is None:
        return None
    way = link.incoming
    return IncomingView(since=way.since, used_at=way.used_at, **_grants(way))
