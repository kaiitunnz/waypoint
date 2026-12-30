"""The files the API serves from its own origin: what keeps each one from
reaching into Waypoint.

A file's address can carry the token, so nothing in a served file may run or
read that address. A page an agent made is the exception: its scripts run, at an
address that holds a key for that one file in place of the token.
"""

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from collections.abc import Callable
from enum import Enum
from pathlib import Path
from typing import Any, Self

PAGE_TYPES = frozenset({"text/html", "application/xhtml+xml"})

# What a page may do, in an origin of its own: run its scripts, handle its forms
# and dialogs, open its links as normal tabs and save its files.
_PAGE_SANDBOX = (
    "sandbox allow-scripts allow-forms allow-modals allow-popups "
    "allow-popups-to-escape-sandbox allow-downloads"
)

# One audio or video type, whole: a list or a ``+xml`` suffix does not match.
_PLAYABLE = re.compile(r"(?:audio|video)/[a-z0-9._-]+(?:;[^,]*)?")

KEY_LIFETIME_SECONDS = 24 * 60 * 60
_SECRET_BYTES = 32

_CREDENTIAL_PARAMS = re.compile(r"([?&](?:token|key)=)[^&\s\"']+")


def is_page(media_type: str) -> bool:
    return media_type.partition(";")[0].strip().lower() in PAGE_TYPES


def served_file_headers(media_type: str) -> dict[str, str]:
    """Headers for a file at an address that can hold the token.

    Every type is sandboxed but a PDF, whose viewer does not load in a sandbox: a
    list of the types a browser runs scripts in would not hold.
    """
    headers = {"X-Content-Type-Options": "nosniff"}
    # The whole value, as a browser takes the last of a comma-joined one.
    value = media_type.strip().lower()
    if value == "application/pdf":
        return headers
    # Chromium shows audio or video opened from its link in a page of its own,
    # which fetches the file again: an opaque origin is refused it.
    headers["Content-Security-Policy"] = (
        "sandbox allow-same-origin" if _PLAYABLE.fullmatch(value) else "sandbox"
    )
    return headers


def page_headers() -> dict[str, str]:
    """Headers for a page at an address that holds only its file's key."""
    return {
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": _PAGE_SANDBOX,
        "Referrer-Policy": "no-referrer",
    }


class KeyCheck(Enum):
    VALID = "valid"
    EXPIRED = "expired"
    INVALID = "invalid"


class FileKeys:
    """Keys that each open one file until they expire, and grant nothing else.

    A key is an expiry and a signature over it and the file's name, so nothing is
    stored per key.
    """

    def __init__(
        self,
        secret: bytes,
        *,
        lifetime_seconds: int = KEY_LIFETIME_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._secret = secret
        self._lifetime = lifetime_seconds
        self._clock = clock

    @classmethod
    def load(cls, path: Path) -> Self:
        """Sign with the secret kept in ``path``, made on first use, so a key
        outlives a restart."""
        return cls(_load_secret(path))

    def issue(self, *file: str) -> str:
        expires = int(self._clock()) + self._lifetime
        return f"{expires}.{self._sign(expires, file)}"

    def check(self, key: str, *file: str) -> KeyCheck:
        stamp, _, signature = key.partition(".")
        # ``int`` refuses a string of thousands of digits.
        if not (len(stamp) <= 12 and stamp.isascii() and stamp.isdigit()):
            return KeyCheck.INVALID
        expires = int(stamp)
        if not hmac.compare_digest(
            signature.encode(), self._sign(expires, file).encode()
        ):
            return KeyCheck.INVALID
        return KeyCheck.EXPIRED if expires < self._clock() else KeyCheck.VALID

    def _sign(self, expires: int, file: tuple[str, ...]) -> str:
        # JSON keeps the parts apart, and escapes what a file name can hold.
        message = json.dumps([expires, *file]).encode()
        return hmac.new(self._secret, message, hashlib.sha256).hexdigest()


def _load_secret(path: Path) -> bytes:
    try:
        secret = path.read_bytes()
    except FileNotFoundError:
        secret = b""
    if len(secret) == _SECRET_BYTES:
        return secret
    secret = secrets.token_bytes(_SECRET_BYTES)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(secret)
    return secret


class RedactCredentials(logging.Filter):
    """Takes the token and file keys out of the request addresses that are
    logged."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(_redacted(arg) for arg in record.args)
        return True


def _redacted(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    return _CREDENTIAL_PARAMS.sub(r"\1...", value)
