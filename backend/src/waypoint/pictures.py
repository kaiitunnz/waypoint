"""Sizing and scaling the pictures the attachment store holds.

Every input is untrusted. The functions block: reading a header is cheap, writing a
thumbnail decodes and belongs in :func:`run_picture_work`.
"""

import asyncio
import logging
import math
import os
import struct
import uuid
import warnings
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, BinaryIO

from PIL import Image, UnidentifiedImageError

log = logging.getLogger(__name__)

THUMBNAIL_SIZES = (256, 640, 1280)
# The narrowest width over height a thumbnail shows; a taller picture is cut.
MIN_ASPECT = 0.42
# The widest width over height a thumbnail shows; a wider picture is cut.
MAX_ASPECT = 5.0
# A picture with more pixels than this is never opened, so never decoded.
MAX_DECODE_PIXELS = 50_000_000

# Pillow refuses a picture of more than twice its limit. For a GIF or a WebP it
# does so before opening allocates a frame or canvas of the size claimed, so this
# limit must stay set.
Image.MAX_IMAGE_PIXELS = MAX_DECODE_PIXELS // 2
# Its warning for a picture it opens all the same, up to twice its limit.
warnings.filterwarnings("ignore", category=Image.DecompressionBombWarning)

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


def read_picture_info(source: bytes | BinaryIO) -> PictureInfo | None:
    """The format and displayed size of a picture, from its header alone. None for
    anything that is not one of the formats Waypoint reads, and for one with more
    than ``MAX_DECODE_PIXELS`` pixels that is not a PNG. A read of ``source`` that
    fails raises its ``OSError``."""
    stream = BytesIO(source) if isinstance(source, bytes) else source
    try:
        with Image.open(stream, formats=_OPEN_FORMATS) as image:
            width, height = image.size
            if _orientation(image) in _SIDEWAYS:
                width, height = height, width
            mime, extension = _FORMATS[image.format or ""]
            return PictureInfo(mime, extension, width, height)
    except Image.DecompressionBombError:
        stream.seek(0)
        return _read_png_header(stream.read(24))
    except OSError as exc:
        # Pillow's own, on a bad file, carry no error number.
        if exc.errno is not None:
            raise
        return None
    except Exception:  # Pillow raises many types on a bad file
        return None


def _read_png_header(data: bytes) -> PictureInfo | None:
    """The size a PNG's first chunk claims, for one too large to open, as a long
    screenshot is."""
    if not data.startswith(b"\x89PNG\r\n\x1a\n") or data[12:16] != b"IHDR":
        return None
    width, height = struct.unpack_from(">II", data, 16)
    return PictureInfo(*_FORMATS["PNG"], width, height)


def write_thumbnail(source: Path, target: Path, size: int) -> bool:
    """Write the shown part of ``source``'s first frame to ``target`` as WebP, its
    longest side at most ``size`` and never enlarged. False when there is no
    thumbnail to give."""
    try:
        with Image.open(source, formats=_OPEN_FORMATS) as image:
            width, height = image.size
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
    except (UnidentifiedImageError, Image.DecompressionBombError):
        # Stored all the same: an SVG, say, or a picture too large to open.
        return False
    except Exception:  # Pillow raises many types on a bad file
        log.warning("no thumbnail for %s", source, exc_info=True)
        return False


def _orientation(image: Image.Image) -> int:
    # ``getexif`` decodes a whole PNG to look past its pixel data, so read the
    # block the header gave.
    if not (raw := image.info.get("exif")):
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
