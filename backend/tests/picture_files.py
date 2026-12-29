"""Made-up picture files for the picture tests."""

import base64
import struct
import zlib
from io import BytesIO
from typing import Any

from PIL import Image

RED = (220, 20, 20)
BLUE = (20, 20, 220)


def picture(
    width: int,
    height: int,
    fmt: str = "PNG",
    color: tuple[int, ...] = RED,
    *,
    mode: str = "RGB",
    **save: Any,
) -> bytes:
    buffer = BytesIO()
    Image.new(mode, (width, height), color).save(buffer, fmt, **save)
    return buffer.getvalue()


def halves(
    width: int, height: int, *, stacked: bool, fmt: str = "PNG", **save: Any
) -> bytes:
    """Red then blue: top and bottom when ``stacked``, else left and right."""
    image = Image.new("RGB", (width, height), RED)
    box = (0, height // 2, width, height) if stacked else (width // 2, 0, width, height)
    image.paste(BLUE, box)
    buffer = BytesIO()
    image.save(buffer, fmt, **save)
    return buffer.getvalue()


def rotated(width: int, height: int, orientation: int) -> bytes:
    """A JPEG stored ``width`` by ``height``, red left and blue right, that its EXIF
    block turns."""
    exif = Image.Exif()
    exif[0x0112] = orientation
    return halves(width, height, stacked=False, fmt="JPEG", exif=exif)


def animated(width: int, height: int) -> bytes:
    frames = [Image.new("RGB", (width, height), color) for color in (RED, BLUE)]
    buffer = BytesIO()
    frames[0].save(
        buffer, "GIF", save_all=True, append_images=frames[1:], duration=50, loop=0
    )
    return buffer.getvalue()


def huge_png(width: int, height: int) -> bytes:
    """A PNG whose header claims far more pixels than its bytes hold."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b"\x00" * 64))
        + chunk(b"IEND", b"")
    )


SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><script/></svg>'


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")
