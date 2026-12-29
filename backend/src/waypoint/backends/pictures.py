"""Pictures that tool results hold as base64.

Each agent knows where its results carry them. The runtime saves them as
attachments of the event, so no event a client gets holds their bytes.
"""

import base64
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote_to_bytes

# Marks the text block that stands where a picture was.
PICTURE_PLACEHOLDER_KEY = "waypoint_picture"

# The picture a content block holds, if it is one.
type PictureReader = Callable[[dict[str, Any]], InlinePicture | None]


@dataclass(frozen=True)
class InlinePicture:
    # Base64 of the picture's file.
    encoded: str
    # What the agent said it is; the content decides.
    mime: str
    # The file's name, where the agent gave one.
    filename: str | None = None


@dataclass(frozen=True)
class PictureSplit:
    """An event with its pictures taken out."""

    # The event's text, without any picture's bytes.
    text: str
    # The event's metadata, likewise; it replaces the event's.
    metadata: dict[str, Any]
    # What was taken out, in order.
    pictures: list[InlinePicture]


def split_blocks(
    blocks: list[Any], picture_of: PictureReader, text_type: str
) -> tuple[list[Any], list[InlinePicture]]:
    """``blocks`` with each picture replaced, where it stood, by a ``text_type``
    block that names its kind, and the pictures in order."""
    kept: list[Any] = []
    pictures: list[InlinePicture] = []
    for block in blocks:
        picture = picture_of(block) if isinstance(block, dict) else None
        if picture is None:
            kept.append(block)
            continue
        pictures.append(picture)
        kept.append(
            {
                "type": text_type,
                "text": f"[{block['type']}]",
                PICTURE_PLACEHOLDER_KEY: True,
            }
        )
    return kept, pictures


def data_url_picture(url: Any, filename: str | None = None) -> InlinePicture | None:
    """What a base64 ``data:`` URL, or a percent-encoded image one, holds under
    the URL's type. It need not be an image."""
    if not isinstance(url, str) or not url.startswith("data:"):
        return None
    header, _, data = url.partition(",")
    mime, *parameters = header.removeprefix("data:").split(";")
    if not data:
        return None
    if "base64" not in parameters:
        # A percent-encoded picture, as an SVG may be written.
        if not mime.startswith("image/"):
            return None
        data = base64.b64encode(unquote_to_bytes(data)).decode("ascii")
    return InlinePicture(data, mime, filename)
