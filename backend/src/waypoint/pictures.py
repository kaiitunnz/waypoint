"""Sizing and scaling the pictures the attachment store holds.

Every input is untrusted. The functions block: reading a header is cheap, writing a
thumbnail decodes and belongs in :func:`run_picture_work`.
"""

import asyncio
import logging
import math
import os
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError

log = logging.getLogger(__name__)

THUMBNAIL_SIZES = (256, 640, 1280)
# The narrowest width over height a thumbnail shows; a taller picture is cut.
MIN_ASPECT = 0.42
# The widest width over height a thumbnail shows; a wider picture is cut.
MAX_ASPECT = 5.0
# A picture with more pixels than this is never decoded.
MAX_DECODE_PIXELS = 50_000_000

# Pillow's own limit would also refuse to read a huge picture's header. Only
# ``write_thumbnail`` decodes, under ``MAX_DECODE_PIXELS``.
Image.MAX_IMAGE_PIXELS = None

# The only decoders untrusted bytes reach.
_OPEN_FORMATS = ("PNG", "JPEG", "GIF", "WEBP", "BMP")
_FORMATS = {
    "PNG": ("image/png", "png"),
    "JPEG": ("image/jpeg", "jpg"),
    # A camera's multi-picture JPEG.
    "MPO": ("image/jpeg", "jpg"),
    "GIF": ("image/gif", "gif"),
    "WEBP": ("image/webp", "webp"),
    "BMP": ("image/bmp", "bmp"),
}
_EXIF_ORIENTATION = 0x0112
# EXIF orientations that lay the stored rows out as columns.
_SIDEWAYS = frozenset({5, 6, 7, 8})
_UPRIGHT = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}
_THUMBNAIL_QUALITY = 80

# Two decodes at a time bound the memory and CPU that pictures take.
_DECODERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pictures")


@dataclass(frozen=True)
class PictureInfo:
    # The type the content is, whatever it was labelled.
    mime: str
    # The file extension of that type, without the dot.
    extension: str
    # Pixels across as displayed, so after EXIF rotation.
    width: int
    # Pixels down as displayed.
    height: int


async def run_picture_work[T](work: Callable[..., T], *args: Any) -> T:
    """Run ``work``, which decodes a picture, off the event loop."""
    return await asyncio.get_running_loop().run_in_executor(_DECODERS, work, *args)


@contextmanager
def replacing(path: Path) -> Iterator[Path]:
    """A new file to write in place of ``path``, moved there when the block ends.
    A block that fails leaves nothing behind."""
    partial = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        yield partial
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)


def read_picture_info(data: bytes) -> PictureInfo | None:
    """The format and displayed size of a picture, from its header alone. None for
    anything that is not one of the formats Waypoint reads."""
    try:
        with Image.open(BytesIO(data), formats=_OPEN_FORMATS) as image:
            width, height = image.size
            if _orientation(image) in _SIDEWAYS:
                width, height = height, width
            mime, extension = _FORMATS[image.format or ""]
            return PictureInfo(mime, extension, width, height)
    except Exception:  # Pillow raises many types on a bad file
        return None


def write_thumbnail(source: Path, target: Path, size: int) -> bool:
    """Write the shown part of ``source``'s first frame to ``target`` as WebP, its
    longest side at most ``size`` and never enlarged. False when there is no
    thumbnail to give."""
    try:
        with Image.open(source, formats=_OPEN_FORMATS) as image:
            width, height = image.size
            if width * height > MAX_DECODE_PIXELS:
                return False
            orientation = _orientation(image)
            shown = (height, width) if orientation in _SIDEWAYS else (width, height)
            scale = size / max(_shown_part(*shown))
            if scale < 1:
                # Decodes a JPEG at the smallest scale that still covers the size.
                image.draft(None, (math.ceil(width * scale), math.ceil(height * scale)))
            picture = _displayable(image, orientation)
        if picture is None:
            return False
        picture = picture.crop((0, 0, *_shown_part(*picture.size)))
        picture.thumbnail((size, size), Image.Resampling.LANCZOS)
        with replacing(target) as partial:
            picture.save(
                partial,
                "WEBP",
                quality=_THUMBNAIL_QUALITY,
                icc_profile=picture.info.get("icc_profile"),
            )
        return True
    except UnidentifiedImageError:
        # An SVG, say, is stored as an image and has no thumbnail.
        return False
    except Exception:  # Pillow raises many types on a bad file
        log.warning("no thumbnail for %s", source, exc_info=True)
        return False


def _orientation(image: Image.Image) -> int:
    # ``getexif`` decodes a whole PNG to look past its pixel data, so read the
    # block the header gave.
    raw = image.info.get("exif")
    if not raw:
        return 1
    exif = Image.Exif()
    try:
        exif.load(raw)
        value = exif.get(_EXIF_ORIENTATION, 1)
    except Exception:  # Pillow raises many types on a bad block
        return 1
    return value if isinstance(value, int) else 1


def _shown_part(width: int, height: int) -> tuple[int, int]:
    if width > height * MAX_ASPECT:
        return math.floor(height * MAX_ASPECT), height
    if width < height * MIN_ASPECT:
        return width, math.floor(width / MIN_ASPECT)
    return width, height


def _displayable(image: Image.Image, orientation: int) -> Image.Image | None:
    """``image`` decoded, upright, and in a mode WebP holds, or None for a depth
    that does not convert."""
    if image.mode.startswith(("I", "F")):
        return None
    alpha = image.has_transparency_data
    # A grey or CMYK profile does not describe the converted colours.
    profile = (
        image.info.get("icc_profile") if image.mode in ("RGB", "RGBA", "P") else None
    )
    picture = image.convert("RGBA" if alpha else "RGB")
    if upright := _UPRIGHT.get(orientation):
        picture = picture.transpose(upright)
    picture.info = {"icc_profile": profile} if profile else {}
    return picture
