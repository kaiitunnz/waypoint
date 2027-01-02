"""This server's identity: an id that never changes and the name people know it by."""

import re
import socket
import uuid
from typing import NamedTuple

MAX_SERVER_NAME_LENGTH = 32
# A name holds no space or shell character, and never reads as an option.
SERVER_NAME_PATTERN = re.compile(
    rf"[A-Za-z0-9][A-Za-z0-9._-]{{0,{MAX_SERVER_NAME_LENGTH - 1}}}"
)
FALLBACK_SERVER_NAME = "waypoint"
# The key under which `/health` says the id, without a sign-in.
SERVER_ID_HEALTH_KEY = "server_id"
SERVER_NAME_RULE = (
    f"a server name is 1 to {MAX_SERVER_NAME_LENGTH} letters, digits, -, _ or ., "
    "starting with a letter or digit"
)


class ServerIdentity(NamedTuple):
    id: str
    name: str


def is_server_name(name: str) -> bool:
    return SERVER_NAME_PATTERN.fullmatch(name) is not None


def default_server_name(hostname: str) -> str:
    """The short host name, made to fit the name rule."""
    # Cutting an IP address at its first dot would leave one number.
    label = hostname if re.fullmatch(r"[\d.]+", hostname) else hostname.split(".")[0]
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", label).lstrip("._-")
    return name[:MAX_SERVER_NAME_LENGTH].rstrip("._-") or FALLBACK_SERVER_NAME


def new_identity() -> ServerIdentity:
    return ServerIdentity(
        id=uuid.uuid4().hex, name=default_server_name(socket.gethostname())
    )
