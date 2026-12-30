"""The files the API serves from its own origin: what keeps each one from
reaching into Waypoint.

A file's address can carry the token, so nothing in a served file may run or
read that address. An HTML or XHTML file is the exception: its scripts run, at an
address that holds a key for that one file in place of the token.
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import time
from enum import Enum
from pathlib import Path
from typing import Self
from urllib.parse import urlencode

from fastapi import status
from fastapi.responses import PlainTextResponse, RedirectResponse

PAGE_TYPES = frozenset({"text/html", "application/xhtml+xml"})

# No ``allow-same-origin``: a page runs in an origin of its own.
_PAGE_SANDBOX = (
    "sandbox allow-scripts allow-forms allow-modals allow-popups "
    "allow-popups-to-escape-sandbox allow-downloads"
)

# One audio or video type, whole: a list or a ``+xml`` suffix does not match.
_PLAYABLE = re.compile(r"(?:audio|video)/[a-z0-9._-]+(?:;[^,]*)?")

KEY_LIFETIME_SECONDS = 24 * 60 * 60
_SECRET_BYTES = 32


def is_page(media_type: str) -> bool:
    return media_type.partition(";")[0].strip().lower() in PAGE_TYPES


def served_file_headers(media_type: str) -> dict[str, str]:
    """Headers for a file at an address that can hold the token.

    Every type but PDF is sandboxed, as a list of script-capable types cannot be
    complete. A PDF viewer does not load in a sandbox.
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


_KEY_REFUSALS = {
    KeyCheck.EXPIRED: (
        status.HTTP_410_GONE,
        "This link to the file has expired. Open the file again from Waypoint.",
    ),
    KeyCheck.INVALID: (
        status.HTTP_403_FORBIDDEN,
        "This link to the file is not valid. Open the file again from Waypoint.",
    ),
}


def redirect_to_key(params: dict[str, str]) -> RedirectResponse:
    """Send a page's reader on to its address that holds no token."""
    return RedirectResponse(
        f"?{urlencode(params)}",
        status_code=status.HTTP_303_SEE_OTHER,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


class FileKeys:
    """Keys that each open one file until they expire, and grant nothing else.

    A key is an expiry and a signature over it and the file's name, so nothing is
    stored per key.
    """

    def __init__(self, secret: bytes) -> None:
        self._secret = secret

    @classmethod
    def load(cls, path: Path) -> Self:
        """Sign with the secret kept in ``path``, made on first use, so a key
        outlives a restart."""
        return cls(_load_secret(path))

    def issue(self, *file: str) -> str:
        stamp = str(int(time.time()) + KEY_LIFETIME_SECONDS)
        return f"{stamp}.{self._sign(stamp, file)}"

    def check(self, key: str, *file: str) -> KeyCheck:
        stamp, _, signature = key.partition(".")
        if not hmac.compare_digest(
            signature.encode(), self._sign(stamp, file).encode()
        ):
            return KeyCheck.INVALID
        # A signed stamp is one ``issue`` wrote.
        return KeyCheck.EXPIRED if int(stamp) < time.time() else KeyCheck.VALID

    def refusal(self, key: str, *file: str) -> PlainTextResponse | None:
        """The answer to a key that does not open ``file``, or ``None`` for one
        that does."""
        if (check := self.check(key, *file)) is KeyCheck.VALID:
            return None
        code, reason = _KEY_REFUSALS[check]
        return PlainTextResponse(reason, status_code=code)

    def _sign(self, stamp: str, file: tuple[str, ...]) -> str:
        # JSON keeps the parts apart, and escapes what a file name can hold.
        message = json.dumps([stamp, *file]).encode()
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
