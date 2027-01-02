"""The stored state of this server's links. A **way** is one direction: a key the
reached server minted, which it keeps as a hash and the calling server keeps to
send."""

from datetime import datetime

from pydantic import BaseModel, SecretStr


class Grants(BaseModel):
    """What a way allows beyond listing and messages. Each starts on."""

    # Read its conversations.
    read: bool = True
    # Reopen an ended session by sending it a message.
    reopen: bool = True


class Incoming(Grants):
    """The other server reaches this one."""

    key_hash: str
    since: datetime
    used_at: datetime | None = None


class Outgoing(Grants):
    """This server reaches the other one."""

    address: str
    key: SecretStr
    # What it allows is the other server's word, as last heard.
    since: datetime
    used_at: datetime | None = None


class Link(BaseModel):
    server_id: str
    name: str
    incoming: Incoming | None = None
    outgoing: Outgoing | None = None
    # The other server ended it.
    ended_at: datetime | None = None


class Invite(Grants):
    """A key minted for a server and not yet taken up."""

    key_hash: str
    server_id: str
    name: str
    expires_at: datetime


class Attempt(BaseModel):
    """A linking this server coordinates, whose answer is not in."""

    server_id: str
    name: str
    address: str
    key: SecretStr
    # The invite for the way back, where the linking makes one.
    invite_hash: str | None
    since: datetime


class PendingEnd(BaseModel):
    """An ending the other server has not heard."""

    server_id: str
    name: str
    address: str
    key: SecretStr
    # Which ways ended, as the other server is told: ours to it, and its to us.
    ours: bool
    theirs: bool
    since: datetime
    # Taken off the list. A later ending with the same server lists it again.
    hidden: bool = False
