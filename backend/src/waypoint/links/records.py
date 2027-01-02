"""The stored state of this server's links. A **way** is one direction: a key the
reached server minted, which it keeps as a hash and the calling server keeps to
send."""

from datetime import datetime

from pydantic import BaseModel, SecretStr


class Incoming(BaseModel):
    """The other server reaches this one."""

    key_hash: str
    read: bool
    since: datetime
    used_at: datetime | None = None


class Outgoing(BaseModel):
    """This server reaches the other one."""

    address: str
    key: SecretStr
    # What the other server last said this way may read.
    read: bool
    since: datetime
    used_at: datetime | None = None


class Link(BaseModel):
    server_id: str
    name: str
    incoming: Incoming | None = None
    outgoing: Outgoing | None = None
    # The other server ended it.
    ended_at: datetime | None = None


class Invite(BaseModel):
    """A key minted for a server and not yet taken up."""

    key_hash: str
    server_id: str
    name: str
    read: bool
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
