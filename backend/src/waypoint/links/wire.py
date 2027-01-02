"""What two linked servers say to each other, and what the app and the CLI say to a
server about its links."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, SecretStr, StringConstraints

from waypoint.schemas import SessionStatus

# The header every call between servers carries its sender's name in.
SERVER_NAME_HEADER = "Waypoint-Server-Name"
# The key under which ``/health`` says a server knows links.
LINKS_HEALTH_KEY = "links"

ServerId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{8,64}$")]
SessionId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,128}$")]
MessageId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{8,64}$")]
# Held to the server-name rule where it is used.
ServerName = Annotated[str, StringConstraints(min_length=1, max_length=64)]
Address = Annotated[str, StringConstraints(min_length=1, max_length=2048)]
# Far above what a link takes, which is refused with a sentence.
MessageText = Annotated[str, StringConstraints(max_length=1_000_000)]


class ServerRef(BaseModel):
    id: ServerId
    name: ServerName


# Between two servers.


class PeerWay(BaseModel):
    """A way back: where to call, and the key to call with."""

    address: Address
    key: SecretStr


class TakeUpRequest(BaseModel):
    server: ServerRef
    back: PeerWay | None = None


class PeerLinkInfo(BaseModel):
    server: ServerRef
    # Whether the key it was asked with may read conversations.
    read: bool


class EndedWays(BaseModel):
    """Which ways the caller has ended."""

    # The caller's way to this server.
    mine: bool
    # This server's way to the caller.
    yours: bool


class Revocation(BaseModel):
    # "taken" means the key is already in use as a link's, and stays so.
    state: Literal["revoked", "taken"]


class PeerSession(BaseModel):
    """What a linked server may know of a session."""

    id: str
    title: str
    backend: str
    transport: str
    status: SessionStatus
    cwd: str
    repo_name: str | None = None
    branch: str | None = None
    model: str | None = None
    created_at: datetime
    updated_at: datetime
    last_event_at: datetime
    focus: bool = False
    spawner_session_id: str | None = None
    tags: dict[str, str] = Field(default_factory=dict)


class PeerMessageRequest(BaseModel):
    # One message keeps one id, however often it is sent.
    message_id: MessageId
    text: MessageText
    sender_session_id: SessionId | None = None
    sender_title: str | None = None
    # Whether the receiver is asked to answer; None decides by the exchange.
    reply: bool | None = None


# Between the app or the CLI and a server.


class ProbeRequest(BaseModel):
    """Whether this server can reach ``address``, and finds ``server`` there."""

    server: ServerRef
    address: Address


class InviteRequest(BaseModel):
    """Mint a key for ``server`` to take up."""

    server: ServerRef
    read: bool = True


class InviteResponse(BaseModel):
    # The one answer that holds a key.
    key: str


class LinkRequest(BaseModel):
    """Make the way to ``server`` with the key it minted, and the way back where
    ``back`` says at which address it is to call this server."""

    server: ServerRef
    address: Address
    key: SecretStr
    back: Address | None = None
    # Whether the way back may read conversations.
    read: bool = True


class LinkUpdateRequest(BaseModel):
    # Whether the other server may read conversations here.
    read: bool | None = None
    # Where this server calls the other one.
    address: Address | None = None


class OutgoingView(BaseModel):
    """This server reaches the other one."""

    address: str
    read: bool
    since: datetime
    used_at: datetime | None = None


class IncomingView(BaseModel):
    """The other server reaches this one."""

    read: bool
    since: datetime
    used_at: datetime | None = None


class LinkView(BaseModel):
    server_id: str
    name: str
    outgoing: OutgoingView | None = None
    incoming: IncomingView | None = None
    # The other server ended it.
    ended_at: datetime | None = None
    # A linking whose answer is not in.
    unfinished: bool = False
    # The other server has not heard of an ending made here.
    unheard: bool = False
    # Messages from it that wait in this server's queues.
    waiting: int = 0


class LinksResponse(BaseModel):
    server: ServerRef
    links: list[LinkView]


class LinkedSendRequest(BaseModel):
    """An agent's message to a session of a linked server."""

    message_id: MessageId
    text: MessageText
    sender_session_id: SessionId | None = None
    reply: bool | None = None
