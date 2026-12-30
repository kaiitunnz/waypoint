"""Sizing and thumbnails of untrusted pictures, and where the store keeps the
pictures that tool results held."""

import errno
import json
import os
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from picture_files import (
    BLUE,
    RED,
    SVG,
    animated,
    b64,
    gif_claiming,
    halves,
    huge_png,
    picture,
    rotated,
    webp_claiming,
)
from waypoint.attachments import AttachmentStore
from waypoint.pictures import read_picture_info, write_thumbnail
from waypoint.schemas import AttachmentKind, AttachmentOrigin


def _pixel(image: Image.Image, x: int, y: int) -> tuple[int, ...]:
    value = image.getpixel((x, y))
    assert isinstance(value, tuple)
    return value


def _close(color: tuple[int, ...], expected: tuple[int, int, int]) -> bool:
    return all(abs(a - b) < 40 for a, b in zip(color[:3], expected, strict=True))


def _thumbnail(tmp_path: Path, data: bytes, size: int) -> Image.Image | None:
    source, target = tmp_path / "source", tmp_path / "thumb.webp"
    source.write_bytes(data)
    if not write_thumbnail(source, target, size):
        assert not target.exists()
        return None
    with Image.open(target) as image:
        assert image.format == "WEBP"
        assert getattr(image, "n_frames", 1) == 1
        return image.convert("RGBA")


@pytest.mark.parametrize(
    ("fmt", "mime"),
    [
        ("PNG", "image/png"),
        ("JPEG", "image/jpeg"),
        ("GIF", "image/gif"),
        ("WEBP", "image/webp"),
        ("BMP", "image/bmp"),
    ],
)
def test_size_and_type_come_from_the_content(fmt: str, mime: str) -> None:
    info = read_picture_info(picture(31, 17, fmt))
    assert info is not None
    assert (info.mime, info.width, info.height) == (mime, 31, 17)


def test_size_is_as_displayed_after_exif_rotation() -> None:
    info = read_picture_info(rotated(40, 20, 6))
    assert info is not None
    assert (info.width, info.height) == (20, 40)


def test_size_is_read_from_the_header_alone() -> None:
    truncated = picture(300, 200)[:80]
    for data, size in (
        (truncated, (300, 200)),
        (animated(30, 20), (30, 20)),
        (huge_png(60_000, 60_000), (60_000, 60_000)),
        # A long screenshot: past the pixel limit, and real.
        (huge_png(2880, 40_000), (2880, 40_000)),
    ):
        info = read_picture_info(data)
        assert info is not None
        assert (info.width, info.height) == size
        assert read_picture_info(BytesIO(data)) == info


def test_a_read_that_fails_is_not_taken_for_no_picture() -> None:
    class Failing(BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            raise OSError(errno.EIO, "read failed")

    with pytest.raises(OSError):
        read_picture_info(Failing(picture(4, 4)))


@pytest.mark.parametrize("data", [b"", b"not a picture", SVG, picture(4, 4)[:12]])
def test_bytes_that_are_no_picture_have_no_size(data: bytes) -> None:
    assert read_picture_info(data) is None


@pytest.mark.parametrize("size", [256, 640, 1280])
def test_thumbnail_longest_side_is_the_size_asked(tmp_path: Path, size: int) -> None:
    thumbnail = _thumbnail(tmp_path, picture(2000, 1000, "JPEG"), size)
    assert thumbnail is not None
    assert thumbnail.size == (size, size // 2)


def test_thumbnail_never_enlarges(tmp_path: Path) -> None:
    thumbnail = _thumbnail(tmp_path, picture(12, 8), 256)
    assert thumbnail is not None
    assert thumbnail.size == (12, 8)


def test_thumbnail_of_a_tall_picture_shows_its_top(tmp_path: Path) -> None:
    thumbnail = _thumbnail(tmp_path, halves(100, 1000, stacked=True), 256)
    assert thumbnail is not None
    # 100 / 0.42 rows from the top: all of them in the red half.
    assert thumbnail.size == (100, 238)
    assert _close(_pixel(thumbnail, 50, 230), RED)


def test_thumbnail_of_a_wide_picture_shows_its_left(tmp_path: Path) -> None:
    thumbnail = _thumbnail(tmp_path, halves(3000, 100, stacked=False), 256)
    assert thumbnail is not None
    assert thumbnail.size == (256, 51)
    assert _close(_pixel(thumbnail, 250, 25), RED)


def test_thumbnail_is_turned_as_exif_says(tmp_path: Path) -> None:
    # Stored red left, blue right; turned a quarter clockwise, red is on top.
    thumbnail = _thumbnail(tmp_path, rotated(400, 200, 6), 256)
    assert thumbnail is not None
    assert thumbnail.size == (128, 256)
    assert _close(_pixel(thumbnail, 64, 20), RED)
    assert _close(_pixel(thumbnail, 64, 236), BLUE)


def test_thumbnail_of_an_animation_is_its_first_frame(tmp_path: Path) -> None:
    thumbnail = _thumbnail(tmp_path, animated(40, 30), 256)
    assert thumbnail is not None
    assert _close(_pixel(thumbnail, 20, 15), RED)


def test_thumbnail_keeps_transparency(tmp_path: Path) -> None:
    thumbnail = _thumbnail(
        tmp_path, picture(20, 20, mode="RGBA", color=(220, 20, 20, 0)), 256
    )
    assert thumbnail is not None
    assert _pixel(thumbnail, 10, 10)[3] == 0


@pytest.mark.parametrize(
    "data",
    [
        b"not a picture",
        SVG,
        picture(300, 200)[:80],
        picture(9, 9, mode="I;16", color=(0,)),
    ],
    ids=["broken", "svg", "truncated", "16-bit"],
)
def test_no_thumbnail_for_what_cannot_be_decoded(tmp_path: Path, data: bytes) -> None:
    assert _thumbnail(tmp_path, data, 256) is None
    assert os.listdir(tmp_path) == ["source"]


@pytest.mark.parametrize(
    "data", [SVG, huge_png(2880, 40_000)], ids=["svg", "long-screenshot"]
)
def test_a_picture_without_thumbnails_is_refused_quietly(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, data: bytes
) -> None:
    assert _thumbnail(tmp_path, data, 256) is None
    assert not caplog.records


@pytest.mark.parametrize(
    "data",
    [
        gif_claiming(20_000, 20_000),
        gif_claiming(20_000, 20_000, disposal=3, transparent=True),
        gif_claiming(8, 20_000),
        webp_claiming(16_000),
        gif_claiming(7_072, 7_072),
    ],
    ids=[
        "gif-cleared",
        "gif-restored",
        "gif-frame-past-screen",
        "webp-canvas",
        "just-over",
    ],
)
def test_a_picture_claiming_too_many_pixels_is_never_opened(
    tmp_path: Path, data: bytes
) -> None:
    Image.core.reset_stats()

    assert read_picture_info(data) is None
    assert _thumbnail(tmp_path, data, 256) is None

    # Pillow's own allocations, which ``tracemalloc`` does not see.
    assert Image.core.get_stats()["allocated_blocks"] == 0


# 7,071 pixels a side is just under 50 million, and 7,072 just over.
@pytest.mark.filterwarnings("ignore::PIL.Image.DecompressionBombWarning")
def test_a_picture_just_under_the_pixel_limit_is_opened() -> None:
    info = read_picture_info(gif_claiming(7_071, 7_071, disposal=1))
    assert info is not None
    assert (info.width, info.height) == (7_071, 7_071)


def test_a_broken_exif_block_costs_only_the_orientation(tmp_path: Path) -> None:
    data = picture(40, 20, "JPEG", exif=b"Exif\x00\x00garbage-not-tiff")
    info = read_picture_info(data)
    assert info is not None
    assert (info.width, info.height) == (40, 20)
    thumbnail = _thumbnail(tmp_path, data, 256)
    assert thumbnail is not None
    assert thumbnail.size == (40, 20)


def test_uploaded_and_sent_images_are_sized(tmp_path: Path) -> None:
    store = AttachmentStore(tmp_path)
    spec = store.save(
        "s", data=rotated(40, 20, 8), filename="a.jpg", content_type="image/jpeg"
    )
    assert (spec.width, spec.height) == (20, 40)
    text = store.save("s", data=b"x", filename="a.txt", content_type=None)
    assert (text.width, text.height) == (None, None)
    broken = store.save("s", data=b"x", filename="a.png", content_type=None)
    assert (broken.width, broken.height) == (None, None)


def test_a_tool_picture_is_stored_once_under_a_digest_of_its_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = AttachmentStore(tmp_path)
    encoded = b64(picture(30, 20))

    def refuse(_data: bytes) -> None:
        pytest.fail("decoded again")

    first = store.save_picture("s", encoded=encoded, mime="image/jpeg")
    with monkeypatch.context() as patch:
        patch.setattr("waypoint.attachments.read_picture_info", refuse)
        again = store.save_picture("s", encoded=encoded, mime="image/png")

    assert again == first
    assert first.origin == AttachmentOrigin.TOOL_RESULT
    # The content names the type, whatever the label said.
    assert (first.mime, first.filename) == ("image/png", "image.png")
    assert (first.width, first.height) == (30, 20)
    assert first.kind == AttachmentKind.IMAGE
    resolved = store.resolve("s", first.id)
    assert resolved is not None
    assert resolved[1].read_bytes() == picture(30, 20)
    assert (
        store.save_picture("s", encoded=b64(picture(31, 20)), mime="image/png").id
        != first.id
    )


@pytest.mark.parametrize(
    ("data", "declared", "mime", "kind"),
    [
        (SVG, "image/svg+xml", "image/svg+xml", AttachmentKind.IMAGE),
        (b"junk", "image/png; x=1", "image/png", AttachmentKind.IMAGE),
        (b"<script>", "text/html", "application/octet-stream", AttachmentKind.FILE),
        (
            b"<script>",
            "image/evil+xml\r\nX: 1",
            "application/octet-stream",
            AttachmentKind.FILE,
        ),
    ],
)
def test_an_unreadable_picture_takes_only_a_known_image_type(
    tmp_path: Path, data: bytes, declared: str, mime: str, kind: AttachmentKind
) -> None:
    spec = AttachmentStore(tmp_path).save_picture("s", encoded=b64(data), mime=declared)
    assert (spec.mime, spec.kind) == (mime, kind)
    assert (spec.width, spec.height) == (None, None)


def test_text_that_is_not_base64_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        AttachmentStore(tmp_path).save_picture("s", encoded="~~~", mime="image/png")


def test_a_picture_that_cannot_be_written_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_args: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("waypoint.pictures.os.replace", full)
    with pytest.raises(OSError):
        AttachmentStore(tmp_path).save_picture(
            "s", encoded=b64(picture(3, 3)), mime="image/png"
        )

    assert os.listdir(tmp_path / "s" / "_pictures") == []


def test_tool_pictures_are_not_files_of_the_session(tmp_path: Path) -> None:
    store = AttachmentStore(tmp_path)
    shot = store.save_picture("s", encoded=b64(picture(3, 3)), mime="image/png")
    upload = store.save("s", data=b"x", filename="a.txt", content_type=None)

    assert [spec.id for spec, _ in store.entries("s")] == [upload.id]
    # An upload is swept when unsent; the transcript's picture stays.
    assert store.sweep("s", ttl_seconds=-1) == 1
    assert store.resolve("s", upload.id) is None
    assert store.resolve("s", shot.id) is not None


def test_deleting_every_file_keeps_the_transcript_pictures(tmp_path: Path) -> None:
    store = AttachmentStore(tmp_path)
    shot = store.save_picture("s", encoded=b64(picture(3, 3)), mime="image/png")
    upload = store.save("s", data=b"x", filename="a.txt", content_type=None)

    store.discard_files("s")
    store.discard_files("no-such-session")

    assert store.resolve("s", upload.id) is None
    assert store.resolve("s", shot.id) is not None
    store.discard("s")
    assert store.resolve("s", shot.id) is None


def test_deleting_all_files_takes_each_sidecar_after_its_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = AttachmentStore(tmp_path)
    specs = [
        store.save("s", data=b"x", filename=f"{at}.png", content_type="image/png")
        for at in range(2)
    ]
    blobs = {f"{spec.id}.json": tmp_path / "s" / spec.filename for spec in specs}
    left_behind: list[bool] = []
    unlink = Path.unlink

    def watching(path: Path, missing_ok: bool = False) -> None:
        if blob := blobs.get(path.name):
            left_behind.append(blob.exists())
        unlink(path, missing_ok)

    iterdir = Path.iterdir

    def sidecars_first(path: Path) -> Iterator[Path]:
        # The order a file system may list them in, at its worst.
        return iter(sorted(iterdir(path), key=lambda child: child.suffix != ".json"))

    monkeypatch.setattr(Path, "unlink", watching)
    monkeypatch.setattr(Path, "iterdir", sidecars_first)
    store.discard_files("s")

    assert left_behind == [False] * len(specs)


def test_deleting_an_attachment_removes_its_thumbnails(tmp_path: Path) -> None:
    store = AttachmentStore(tmp_path)
    shot = store.save_picture("s", encoded=b64(picture(900, 900)), mime="image/png")
    thumbnail = store.thumbnail("s", shot.id, 256)
    assert thumbnail is not None

    assert store.delete("s", shot.id) is True

    assert not thumbnail.exists()
    assert store.cached_thumbnail("s", shot.id, 256) is None
    assert store.thumbnail("s", shot.id, 256) is None


def test_a_thumbnail_is_made_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = AttachmentStore(tmp_path)
    shot = store.save_picture("s", encoded=b64(picture(900, 900)), mime="image/png")
    first = store.thumbnail("s", shot.id, 640)
    assert first is not None

    def refuse(*_args: object) -> bool:
        raise AssertionError("written twice")

    monkeypatch.setattr("waypoint.attachments.write_thumbnail", refuse)
    assert store.thumbnail("s", shot.id, 640) == first


def test_no_thumbnail_for_a_file_that_is_not_an_image(tmp_path: Path) -> None:
    store = AttachmentStore(tmp_path)
    spec = store.save("s", data=picture(9, 9), filename="a.bin", content_type="x/y")
    assert store.thumbnail("s", spec.id, 256) is None


def test_copying_a_session_copies_its_files_under_the_same_ids(tmp_path: Path) -> None:
    store = AttachmentStore(tmp_path)
    shot = store.save_picture("a", encoded=b64(picture(3, 3)), mime="image/png")
    sent = store.save("a", data=b"sent", filename="a.txt", content_type=None)
    store.mark_sent("a", [sent.id])
    pinned = store.save("a", data=b"pinned", filename="b.txt", content_type=None)
    store.mark_pinned("a", [pinned.id])

    store.copy_session("a", "b")
    store.discard("a")

    for spec, data in ((shot, picture(3, 3)), (sent, b"sent"), (pinned, b"pinned")):
        resolved = store.resolve("b", spec.id)
        assert resolved is not None
        assert resolved[1].read_bytes() == data
    # The fork's own sweep still knows which files to keep.
    assert store.sweep("b", ttl_seconds=-1) == 0


def test_a_file_that_cannot_be_copied_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = AttachmentStore(tmp_path)
    lost = store.save("a", data=b"lost", filename="lost.txt", content_type=None)
    kept = store.save("a", data=b"kept", filename="kept.txt", content_type=None)
    link = os.link

    def fail(source: Path, destination: Path) -> None:
        if source.name == "lost.txt":
            raise PermissionError("no")
        link(source, destination)

    monkeypatch.setattr("waypoint.attachments._link_or_copy", fail)
    store.copy_session("a", "b")

    assert store.resolve("b", lost.id) is None
    assert store.resolve("b", kept.id) is not None


def test_a_file_system_without_hard_links_gets_a_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = AttachmentStore(tmp_path)
    spec = store.save("a", data=b"data", filename="a.txt", content_type=None)

    def refuse(*_args: object) -> None:
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr("waypoint.attachments.os.link", refuse)
    store.copy_session("a", "b")
    store.discard("a")

    resolved = store.resolve("b", spec.id)
    assert resolved is not None
    assert resolved[1].read_bytes() == b"data"


@pytest.mark.parametrize("data", [b"[1, 2]", b"\xff\xfe\x00"], ids=["list", "bytes"])
def test_an_upload_named_like_a_sidecar_does_not_stop_a_copy(
    tmp_path: Path, data: bytes
) -> None:
    store = AttachmentStore(tmp_path)
    store.save("a", data=data, filename=f"{'0' * 32}.json", content_type=None)
    kept = store.save("a", data=b"kept", filename="kept.txt", content_type=None)
    shot = store.save_picture("a", encoded=b64(picture(3, 3)), mime="image/png")

    store.copy_session("a", "b")

    assert store.resolve("b", kept.id) is not None
    assert store.resolve("b", shot.id) is not None


def test_a_forged_sidecar_cannot_reach_outside_the_session(tmp_path: Path) -> None:
    store = AttachmentStore(tmp_path / "attachments")
    (tmp_path / "secret").write_text("secret")
    forged = "0" * 32
    sidecar = {
        "id": forged,
        "filename": "x",
        "mime": "a/b",
        "size": 1,
        "kind": "file",
        "stored_name": "../../secret",
    }
    # An upload is renamed, so this is a file already stored under that name.
    store.save("a", data=b"x", filename="x.txt", content_type=None)
    (tmp_path / "attachments" / "a" / f"{forged}.json").write_text(json.dumps(sidecar))

    assert store.resolve("a", forged) is None
    store.copy_session("a", "b")
    assert store.resolve("b", forged) is None
    assert store.delete("a", forged) is True
    assert (tmp_path / "secret").read_text() == "secret"
