"""The files the API serves from its own origin: what keeps each one from
reaching into Waypoint.

A file's address can carry the token, and a browser can send the address on from
anything it renders as markup, script or none. So only a raster image, audio,
video or a PDF is served at that address. Any other file is sent on to an address
that holds a key for that one file, where an HTML or XHTML file may run its
scripts.
"""

import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import tempfile
import time
from contextlib import suppress
from enum import Enum
from pathlib import Path
from typing import Self
from urllib.parse import urlencode

from fastapi import status
from fastapi.responses import PlainTextResponse, RedirectResponse

PAGE_TYPES = frozenset({"text/html", "application/xhtml+xml"})

# Python 3.12 knows this type only where the system's table lists it.
mimetypes.add_type("image/webp", ".webp")

# No ``allow-same-origin``: a page runs in an origin of its own.
_PAGE_SANDBOX = (
    "sandbox allow-scripts allow-forms allow-modals allow-popups "
    "allow-popups-to-escape-sandbox allow-downloads"
)

# One audio or video type, whole: a list or a ``+xml`` suffix does not match.
_PLAYABLE = re.compile(r"(?:audio|video)/[a-z0-9._-]+(?:;[^,]*)?")
# One raster image type or PDF, whole.
_PICTURE_OR_PDF = re.compile(
    r"(?:image/(?:png|apng|jpeg|gif|webp|avif|bmp|x-icon|vnd\.microsoft\.icon)"
    r"|application/pdf)(?:;[^,]*)?"
)

KEY_LIFETIME_SECONDS = 24 * 60 * 60
_SECRET_BYTES = 32


def stays_at_token_address(media_type: str) -> bool:
    """Whether a file of this type is served at an address that holds the token:
    no browser renders it as markup."""
    value = media_type.strip().lower()
    return bool(_PICTURE_OR_PDF.fullmatch(value) or _PLAYABLE.fullmatch(value))


def served_file_headers(media_type: str) -> dict[str, str]:
    """Headers for a served file that runs nothing.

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


def keyed_file_headers(media_type: str) -> dict[str, str]:
    """Headers for a file at an address that holds only its key."""
    headers = served_file_headers(media_type)
    if media_type.partition(";")[0].strip().lower() in PAGE_TYPES:
        headers["Content-Security-Policy"] = _PAGE_SANDBOX
    headers["Referrer-Policy"] = "no-referrer"
    return headers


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
    """Send a file's reader on to its address that holds no token."""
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
    """The secret ``path`` holds, made there first where it holds none.

    Another process may be making one too, so the one returned is read back.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    while True:
        try:
            secret = path.read_bytes()
        except FileNotFoundError:
            pass
        else:
            if len(secret) == _SECRET_BYTES:
                return secret
            path.unlink(missing_ok=True)
        # ``mkstemp`` makes the file 0600, and a link never replaces one.
        descriptor, draft = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(secrets.token_bytes(_SECRET_BYTES))
            with suppress(FileExistsError):
                os.link(draft, path)
        finally:
            os.unlink(draft)
