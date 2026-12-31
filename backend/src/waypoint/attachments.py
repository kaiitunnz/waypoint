import base64
import hashlib
import json
import logging
import mimetypes
import os
import re
import shutil
import threading
import time
import unicodedata
import uuid
from collections.abc import Collection, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

from waypoint.pictures import (
    THUMBNAIL_SIZES,
    read_picture_info,
    replacing,
    write_thumbnail,
)
from waypoint.schemas import AttachmentKind, AttachmentOrigin, AttachmentSpec

log = logging.getLogger(__name__)

_UNSAFE_CHARS = re.compile(r"[^A-Za-z0-9._-]+")
_ATTACHMENT_ID = re.compile(r"[0-9a-f]{32}")
# A file system takes 255 bytes in a name; this leaves room for a " (n)" suffix.
_MAX_NAME_BYTES = 200
# A suffix longer than this is part of the name, not an extension.
_MAX_SUFFIX_BYTES = 32
_DEFAULT_MIME = "application/octet-stream"
_IMAGE_MIME_PREFIX = "image/"
_LISTING_HEADING = "Attached files:"
# Index of ids referenced by a sent message; its stem isn't a uuid so it's
# transparent to entries()/sweep, which only consider sidecars.
_SENT_INDEX = "_sent.json"
# Index of ids the user explicitly pinned to survive the orphan sweep even
# without being sent. Same transparent-to-sidecars shape as _SENT_INDEX.
_PINNED_INDEX = "_pinned.json"
# Maps an attachment id to the inbox item ids that pin it against the sweep:
# ``{"<attachment-id>": ["<inbox-item-id>", ...]}``. Its stem isn't a uuid, so
# it's transparent to entries()/sweep like the other indexes.
_INBOX_REFS_INDEX = "_inbox_refs.json"
# Same shape as _INBOX_REFS_INDEX, but keyed by message-schedule id: a pending
# schedule's attachments must survive the orphan sweep until the schedule
# resolves (an idle queue can outlive the normal TTL).
_SCHEDULE_REFS_INDEX = "_schedule_refs.json"
# Held-message pins: attachments of a message a focused session is holding.
_HELD_REFS_INDEX = "_held_refs.json"
# The pictures tool results held. No uploaded name starts with ``_``, and the
# listing and the sweep read the session folder alone, so neither sees them.
_PICTURES_DIR = "_pictures"
# Thumbnails, written on first use.
_THUMBNAILS_DIR = "_thumbs"
# Image types a tool may declare for bytes Waypoint cannot read, with their
# extensions; anything else is stored as bytes of no type.
_DECLARED_IMAGE_TYPES = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/bmp": "bmp",
    "image/svg+xml": "svg",
    "image/avif": "avif",
    "image/heic": "heic",
    "image/heif": "heif",
    "image/tiff": "tiff",
    "image/x-icon": "ico",
}


def _sanitize_component(value: str, *, fallback: str) -> str:
    cleaned = _UNSAFE_CHARS.sub("_", Path(value).name).strip("._")
    return (cleaned or fallback)[:128]


def _safe_filename(value: str, *, fallback: str) -> str:
    """A name for an upload's file: ``value``'s last component, with each run of
    anything but a letter, mark or digit of any script, or one of ``._-``, as
    ``_``. It keeps its extension, fits a file system, and is not a sidecar's."""
    kept = "".join(
        char if char in "._-" or unicodedata.category(char)[0] in "LMN" else "\0"
        for char in Path(value).name
    )
    stem, suffix = os.path.splitext(re.sub("\0+", "_", kept))
    stem, suffix = stem.lstrip("._"), suffix.rstrip("._")
    if len(suffix.encode()) > _MAX_SUFFIX_BYTES:
        stem, suffix = stem + suffix, ""
    if not suffix:
        stem = stem.rstrip("._")
    budget = _MAX_NAME_BYTES - len(suffix.encode())
    stem = stem.encode()[:budget].decode(errors="ignore") or fallback
    # A file named like a sidecar would be read as one.
    if suffix == ".json" and _ATTACHMENT_ID.fullmatch(stem):
        stem += "_"
    return stem + suffix


def _kind_for(mime: str) -> AttachmentKind:
    if mime.startswith(_IMAGE_MIME_PREFIX):
        return AttachmentKind.IMAGE
    return AttachmentKind.FILE


class PictureSize(NamedTuple):
    """A picture's size in pixels, as displayed."""

    width: int
    height: int


@dataclass(frozen=True)
class ResolvedAttachment:
    """An uploaded attachment paired with its on-disk host path.

    Backends consume this when delivering input: image-capable backends read
    the bytes (or reference the path) natively, while text-only transports
    fall back to :func:`append_attachment_paths`.
    """

    spec: AttachmentSpec
    path: Path

    @property
    def is_image(self) -> bool:
        return self.spec.kind == AttachmentKind.IMAGE

    def read_base64(self) -> str:
        return base64.b64encode(self.path.read_bytes()).decode("ascii")

    def to_data_url(self) -> str:
        return f"data:{self.spec.mime};base64,{self.read_base64()}"


def append_attachment_paths(text: str, attachments: list[ResolvedAttachment]) -> str:
    """Append absolute attachment paths to ``text`` for text-only transports.

    The underlying CLI agent reads the referenced files itself, so this is the
    universal fallback for transports without native attachment support (the
    tmux/Terminal transport) and for non-image files on transports that only
    embed images inline.
    """
    if not attachments:
        return text
    return _with_listing(text, [str(attachment.path) for attachment in attachments])


def pane_attachment_segments(
    text: str, attachments: list[ResolvedAttachment]
) -> list[tuple[str, bool]]:
    """``text`` and its attachment listing as ``(chunk, paste)`` segments.

    Non-image paths are listed as in :func:`append_attachment_paths`. Image paths
    follow as one pasted line, last: the TUI loads a pasted image asynchronously
    and drops its chip wherever the cursor is when loading finishes.
    """
    if not attachments:
        return [(text, False)]
    files = [str(a.path) for a in attachments if not a.is_image]
    images = " ".join(str(a.path) for a in attachments if a.is_image)
    if not images:
        return [(_with_listing(text, files), False)]
    return [(_with_listing(text, [*files, ""]), False), (images, True)]


def without_listing(text: str) -> str:
    """``text`` as typed, without the attachment listing added to it."""
    head = f"{_LISTING_HEADING}\n"
    if text.startswith(head):
        return ""
    return text.split(f"\n\n{head}", 1)[0]


def _with_listing(text: str, entries: list[str]) -> str:
    listing = "\n".join(f"- {entry}" for entry in entries)
    block = f"{_LISTING_HEADING}\n{listing}"
    return f"{text}\n\n{block}" if text else block


def _write_unique(session_dir: Path, name: str, data: bytes) -> str:
    """Write ``data`` under ``name`` in ``session_dir``, suffixing `` (1)``,
    `` (2)`` … on collision, and return the stored filename. Uses exclusive
    create so two concurrent uploads of the same name never clobber each other.
    A write that fails leaves no file.
    """
    stem, suffix = Path(name).stem, Path(name).suffix
    candidate = name
    counter = 1
    while True:
        path = session_dir / candidate
        try:
            handle = path.open("xb")
        except FileExistsError:
            candidate = f"{stem} ({counter}){suffix}"
            counter += 1
            continue
        try:
            with handle:
                handle.write(data)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return candidate


def _write_atomic(path: Path, data: bytes) -> None:
    with replacing(path) as partial:
        partial.write_bytes(data)


def _sync(path: Path) -> None:
    """Flush a file's content, or a folder's entries, to the disk."""
    handle = os.open(path, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def picture_id(encoded: str) -> str:
    """The id of a tool picture: a digest of its base64, so it never names other
    bytes."""
    digest = hashlib.sha256(encoded.encode("utf-8", "surrogatepass"))
    return digest.hexdigest()[:32]


def _decode_picture(encoded: str) -> bytes:
    """Raises ``ValueError`` for text that is not base64."""
    return base64.b64decode("".join(encoded.split()), validate=True)


def _picture_spec(
    attachment_id: str, data: bytes, mime: str, filename: str | None
) -> tuple[AttachmentSpec, str]:
    """A tool picture's spec and the name its file is stored under."""
    if (info := read_picture_info(data)) is not None:
        mime, extension = info.mime, info.extension
    else:
        mime = mime.partition(";")[0].strip().lower()
        if mime not in _DECLARED_IMAGE_TYPES:
            mime = _DEFAULT_MIME
        extension = _DECLARED_IMAGE_TYPES.get(mime, "bin")
    spec = AttachmentSpec(
        id=attachment_id,
        filename=_safe_filename(filename or "", fallback=f"image.{extension}"),
        mime=mime,
        size=len(data),
        kind=_kind_for(mime),
        origin=AttachmentOrigin.TOOL_RESULT,
        width=info.width if info else None,
        height=info.height if info else None,
    )
    return spec, f"{attachment_id}.{extension}"


def _stored_name(sidecar: Any) -> str | None:
    """The file a parsed sidecar names, if it stays inside the session folder. An
    upload named like a sidecar can claim anything."""
    if not isinstance(sidecar, dict):
        return None
    if not isinstance(name := sidecar.get("stored_name"), str):
        return None
    path = Path(name)
    return None if path.is_absolute() or ".." in path.parts else name


def _is_sidecar(path: Path) -> bool:
    return path.suffix == ".json" and _ATTACHMENT_ID.fullmatch(path.stem) is not None


def _find_sidecar(
    session_dir: Path, attachment_id: str
) -> tuple[Path, dict[str, Any]] | None:
    """The attachment's sidecar and what it holds. A file of that name that does
    not record the id is someone's upload."""
    name = f"{attachment_id}.json"
    for folder in (session_dir, session_dir / _PICTURES_DIR):
        if not (sidecar := folder / name).is_file():
            continue
        try:
            recorded = json.loads(sidecar.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if isinstance(recorded, dict) and recorded.get("id") == attachment_id:
            return sidecar, recorded
    return None


class _Located(NamedTuple):
    # The attachment's sidecar.
    sidecar: Path
    # What the sidecar holds.
    recorded: dict[str, Any]
    # The file the sidecar names, which may be gone.
    blob: Path


def _locate(session_dir: Path, attachment_id: str) -> _Located | None:
    if not _ATTACHMENT_ID.fullmatch(attachment_id):
        return None
    if (found := _find_sidecar(session_dir, attachment_id)) is None:
        return None
    sidecar, recorded = found
    if (stored_name := _stored_name(recorded)) is None:
        return None
    return _Located(sidecar, recorded, session_dir / stored_name)


def _record_size(located: _Located) -> dict[str, Any]:
    """What a sidecar holds with the size its picture's header gives, or a null one
    for a header that gives none, written back to it."""
    with located.blob.open("rb") as handle:
        info = read_picture_info(handle)
    sized = {
        **located.recorded,
        "width": info.width if info else None,
        "height": info.height if info else None,
    }
    before = located.sidecar.stat()
    with replacing(located.sidecar) as partial:
        partial.write_bytes(json.dumps(sized).encode("utf-8"))
        # The files list and the sweep read an upload's time off its sidecar.
        os.utime(partial, ns=(before.st_atime_ns, before.st_mtime_ns))
    # A delete removes the file before its sidecar: with the file gone, drop what
    # was just written.
    if not located.blob.is_file():
        located.sidecar.unlink(missing_ok=True)
    return sized


def append_attachments(
    metadata: dict[str, Any], specs: Sequence[AttachmentSpec]
) -> None:
    """Add ``specs`` to ``metadata["attachments"]``, each id once, leaving the
    list it held unchanged."""
    if not specs:
        return
    # What an event already stores need not be a list of specs.
    attachments = (
        list(stored) if isinstance(stored := metadata.get("attachments"), list) else []
    )
    held = [entry.get("id") for entry in attachments if isinstance(entry, dict)]
    for spec in specs:
        if spec.id not in held:
            held.append(spec.id)
            attachments.append(spec.model_dump(mode="json"))
    metadata["attachments"] = attachments


def _thumbnail_path(session_dir: Path, attachment_id: str, size: int) -> Path:
    return session_dir / _THUMBNAILS_DIR / f"{attachment_id}-{size}.webp"


def _link_or_copy(source: Path, destination: Path) -> None:
    try:
        os.link(source, destination)
    except FileExistsError:
        return
    except OSError:
        shutil.copy2(source, destination)


class AttachmentStore:
    """Persists uploaded blobs under a per-session directory and resolves
    server-issued ids back to their host path.

    Layout: ``<root>/<session_id>/<name>`` for the blob — the sanitized
    original filename, de-duplicated with `` (1)``, `` (2)`` … so the path
    handed to path-based agents stays legible — plus a ``<id>.json`` sidecar
    holding the :class:`AttachmentSpec` and that stored name. The id is
    server-generated and the only key the client ever sends back, so a hostile
    client cannot point resolution at an arbitrary path.

    A picture a tool result held lives under ``_pictures/`` in the same way, with
    a digest of its content as its id. Thumbnails are cached under ``_thumbs/``.
    """

    def __init__(self, root: Path) -> None:
        self._root = root
        # Serialises each id index's read and rewrite across threads.
        self._index_lock = threading.Lock()

    def _session_dir(self, session_id: str) -> Path:
        return self._root / _sanitize_component(session_id, fallback="session")

    def save(
        self,
        session_id: str,
        *,
        data: bytes,
        filename: str,
        content_type: str | None,
        origin: AttachmentOrigin | None = None,
    ) -> AttachmentSpec:
        attachment_id = uuid.uuid4().hex
        clean_name = _safe_filename(filename, fallback="file")
        mime = content_type or mimetypes.guess_type(clean_name)[0] or _DEFAULT_MIME
        session_dir = self._session_dir(session_id)
        session_dir.mkdir(parents=True, exist_ok=True)
        stored_name = _write_unique(session_dir, clean_name, data)
        try:
            kind = _kind_for(mime)
            info = read_picture_info(data) if kind == AttachmentKind.IMAGE else None
            spec = AttachmentSpec(
                id=attachment_id,
                # The de-duplicated on-disk name, so the filename shown/downloaded
                # matches the stored blob and colliding uploads never share a name.
                filename=stored_name,
                mime=mime,
                size=len(data),
                kind=kind,
                origin=origin,
                width=info.width if info else None,
                height=info.height if info else None,
            )
            sidecar = {**spec.model_dump(mode="json"), "stored_name": stored_name}
            _write_atomic(
                session_dir / f"{attachment_id}.json",
                json.dumps(sidecar).encode("utf-8"),
            )
        except BaseException:
            # Without its sidecar the blob is not listed and no sweep takes it.
            (session_dir / stored_name).unlink(missing_ok=True)
            raise
        return spec

    def save_picture(
        self,
        session_id: str,
        *,
        encoded: str,
        mime: str,
        filename: str | None = None,
    ) -> AttachmentSpec:
        """Store a picture a tool returned or opened, given as base64. A picture
        stored already is neither decoded nor written again.

        Raises ``ValueError`` for text that is not base64.
        """
        attachment_id = picture_id(encoded)
        if resolved := self.resolve(session_id, attachment_id):
            spec, _ = resolved
            return spec
        data = _decode_picture(encoded)
        spec, name = _picture_spec(attachment_id, data, mime, filename)
        pictures_dir = self._session_dir(session_id) / _PICTURES_DIR
        pictures_dir.mkdir(parents=True, exist_ok=True)
        _write_atomic(pictures_dir / name, data)
        sidecar = {
            **spec.model_dump(mode="json"),
            "stored_name": f"{_PICTURES_DIR}/{name}",
        }
        _write_atomic(
            pictures_dir / f"{attachment_id}.json",
            json.dumps(sidecar).encode("utf-8"),
        )
        return spec

    def preview_picture(
        self,
        session_id: str,
        *,
        encoded: str,
        mime: str,
        filename: str | None = None,
    ) -> tuple[AttachmentSpec, bool]:
        """The spec ``save_picture`` would return, and whether the picture is
        stored already. Writes nothing. Raises ``ValueError`` as it does."""
        attachment_id = picture_id(encoded)
        if resolved := self.resolve(session_id, attachment_id):
            return resolved[0], True
        data = _decode_picture(encoded)
        return _picture_spec(attachment_id, data, mime, filename)[0], False

    def secure_picture(self, session_id: str, encoded: str) -> None:
        """Make sure a saved picture holds these bytes and has reached the disk,
        for a caller about to drop its other copy. Raises ``OSError`` otherwise."""
        session_dir = self._session_dir(session_id)
        located = _locate(session_dir, picture_id(encoded))
        if located is None:
            raise FileNotFoundError(f"no stored picture of {session_id}")
        data = _decode_picture(encoded)
        if not located.blob.is_file() or located.blob.read_bytes() != data:
            _write_atomic(located.blob, data)
        for path in (located.blob, located.sidecar):
            _sync(path)
        for folder in (located.blob.parent, session_dir, self._root):
            _sync(folder)

    def resolve(
        self, session_id: str, attachment_id: str
    ) -> tuple[AttachmentSpec, Path] | None:
        located = _locate(self._session_dir(session_id), attachment_id)
        if located is None or not located.blob.is_file():
            return None
        return AttachmentSpec.model_validate(located.recorded), located.blob

    def picture_sizes(
        self, session_id: str, attachment_ids: Sequence[str], max_reads: int
    ) -> dict[str, PictureSize]:
        """``picture_sizes_of`` for attachments of one session, by attachment id."""
        refs = [(session_id, attachment_id) for attachment_id in attachment_ids]
        sizes = self.picture_sizes_of(refs, max_reads)
        return {attachment_id: size for (_, attachment_id), size in sizes.items()}

    def picture_sizes_of(
        self, refs: Sequence[tuple[str, str]], max_reads: int
    ) -> dict[tuple[str, str], PictureSize]:
        """The size of each ``(session_id, attachment_id)`` that has one. A sidecar
        without sizes gets them from its picture's header, at most ``max_reads`` in
        the order given. Blocking."""
        sizes: dict[tuple[str, str], PictureSize] = {}
        for session_id, attachment_id in dict.fromkeys(refs):
            try:
                session_dir = self._session_dir(session_id)
                if (located := _locate(session_dir, attachment_id)) is None:
                    continue
                recorded = located.recorded
                if "width" not in recorded:
                    if max_reads <= 0 or not located.blob.is_file():
                        continue
                    max_reads -= 1
                    recorded = _record_size(located)
            except (OSError, ValueError):
                log.warning(
                    "cannot size attachment %s of %s",
                    attachment_id,
                    session_id,
                    exc_info=True,
                )
                continue
            width, height = recorded.get("width"), recorded.get("height")
            if isinstance(width, int) and isinstance(height, int):
                sizes[session_id, attachment_id] = PictureSize(width, height)
        return sizes

    def cached_thumbnail(
        self, session_id: str, attachment_id: str, size: int
    ) -> Path | None:
        if not _ATTACHMENT_ID.fullmatch(attachment_id):
            return None
        path = _thumbnail_path(self._session_dir(session_id), attachment_id, size)
        return path if path.is_file() else None

    def thumbnail(self, session_id: str, attachment_id: str, size: int) -> Path | None:
        """An image attachment's thumbnail, written on first use. ``None`` when
        there is none to give. Blocking, and decodes the picture."""
        if cached := self.cached_thumbnail(session_id, attachment_id, size):
            return cached
        if (resolved := self.resolve(session_id, attachment_id)) is None:
            return None
        spec, source = resolved
        if spec.kind != AttachmentKind.IMAGE:
            return None
        target = _thumbnail_path(self._session_dir(session_id), attachment_id, size)
        try:
            target.parent.mkdir(exist_ok=True)
        except OSError:
            log.warning("no thumbnail folder for %s", session_id, exc_info=True)
            return None
        return target if write_thumbnail(source, target, size) else None

    def copy_session(
        self,
        source_session_id: str,
        target_session_id: str,
        only: Collection[str] | None = None,
    ) -> None:
        """Copy the attachments of one session into another under the same ids, so
        that events cloned between them keep their files: all of them, or those in
        ``only``. One that cannot be copied is left out. Blocking."""
        source = self._session_dir(source_session_id)
        target = self._session_dir(target_session_id)
        for sidecar in [
            *source.glob("*.json"),
            *source.glob(f"{_PICTURES_DIR}/*.json"),
        ]:
            if not _is_sidecar(sidecar) or (
                only is not None and sidecar.stem not in only
            ):
                continue
            try:
                raw = json.loads(sidecar.read_text(encoding="utf-8"))
                if (stored_name := _stored_name(raw)) is None:
                    continue
                copy = target / stored_name
                copy.parent.mkdir(parents=True, exist_ok=True)
                _link_or_copy(source / stored_name, copy)
                shutil.copy2(sidecar, target / sidecar.relative_to(source))
            except (OSError, ValueError):
                log.warning("cannot copy attachment %s", sidecar, exc_info=True)
        for index_name in (_SENT_INDEX, _PINNED_INDEX):
            held = self._read_id_index(source, index_name)
            self._add_to_index(
                target_session_id,
                index_name,
                sorted(held if only is None else held.intersection(only)),
            )

    def entries(self, session_id: str) -> list[tuple[AttachmentSpec, float]]:
        """Every file in the session, each paired with its upload time (sidecar
        mtime), newest first. The pictures of tool results are not files of the
        session and are left out. Skips anything that isn't a valid sidecar so a
        user-uploaded ``*.json`` blob is never mistaken for one."""
        session_dir = self._session_dir(session_id)
        if not session_dir.is_dir():
            return []
        out: list[tuple[AttachmentSpec, float]] = []
        for sidecar in session_dir.glob("*.json"):
            if not _is_sidecar(sidecar):
                continue
            try:
                raw = json.loads(sidecar.read_text(encoding="utf-8"))
                spec = AttachmentSpec.model_validate(raw)
                mtime = sidecar.stat().st_mtime
            except (OSError, ValueError):
                continue
            out.append((spec, mtime))
        out.sort(key=lambda item: item[1], reverse=True)
        return out

    def delete(self, session_id: str, attachment_id: str) -> bool:
        """Remove a single attachment's blob and sidecar. Returns whether it
        existed; best-effort on the file removals, so it never raises."""
        if not _ATTACHMENT_ID.fullmatch(attachment_id):
            return False
        session_dir = self._session_dir(session_id)
        try:
            found = _find_sidecar(session_dir, attachment_id)
        except OSError:
            found = None
        if found is None:
            return False
        sidecar, recorded = found
        if stored_name := _stored_name(recorded):
            (session_dir / stored_name).unlink(missing_ok=True)
        sidecar.unlink(missing_ok=True)
        for size in THUMBNAIL_SIZES:
            _thumbnail_path(session_dir, attachment_id, size).unlink(missing_ok=True)
        return True

    def mark_sent(self, session_id: str, attachment_ids: list[str]) -> None:
        """Record ids carried by a sent message so the sweep never reaps them
        (a sent file is referenced by the transcript and must survive)."""
        self._add_to_index(session_id, _SENT_INDEX, attachment_ids)

    def mark_pinned(self, session_id: str, attachment_ids: list[str]) -> None:
        """Pin ids so the sweep never reaps them, independent of being sent —
        the user-intent "keep this durably" signal."""
        self._add_to_index(session_id, _PINNED_INDEX, attachment_ids)

    def pinned_ids(self, session_id: str) -> set[str]:
        """Ids currently pinned in this session, for surfacing pin state."""
        return self._read_id_index(self._session_dir(session_id), _PINNED_INDEX)

    def unmark_pinned(self, session_id: str, attachment_ids: list[str]) -> None:
        """Drop ids from the pin index, re-exposing them to the orphan sweep."""
        ids = {aid for aid in attachment_ids if _ATTACHMENT_ID.fullmatch(aid)}
        if not ids:
            return
        session_dir = self._session_dir(session_id)
        if not session_dir.is_dir():
            return
        with self._index_lock:
            remaining = self._read_id_index(session_dir, _PINNED_INDEX) - ids
            self._write_id_index(session_dir, _PINNED_INDEX, remaining)

    def mark_inbox_references(
        self, session_id: str, item_id: str, attachment_ids: list[str]
    ) -> None:
        """Pin each resolvable attachment against ``item_id`` so the sweep keeps
        it while that inbox item exists. Idempotent."""
        self._mark_owner_references(
            session_id, item_id, attachment_ids, _INBOX_REFS_INDEX
        )

    def release_inbox_references(
        self, session_id: str, item_id: str, attachment_ids: list[str]
    ) -> None:
        """Drop ``item_id``'s pin from each attachment. Idempotent and tolerant
        of an already-discarded session/attachment; never raises."""
        self._release_owner_references(
            session_id, item_id, attachment_ids, _INBOX_REFS_INDEX
        )

    def inbox_referenced_ids(self, session_id: str) -> set[str]:
        """Attachment ids pinned by one or more inbox items in this session."""
        return self._owner_referenced_ids(session_id, _INBOX_REFS_INDEX)

    def reconcile_inbox_references(self, live_item_ids: set[str]) -> int:
        """Drop pins whose inbox item is not in ``live_item_ids``, across every
        session index, and return how many were removed. Startup repair for a
        crash that pinned a ref before its row committed; never raises."""
        return self._reconcile_owner_references(live_item_ids, _INBOX_REFS_INDEX)

    def mark_schedule_references(
        self, session_id: str, schedule_id: str, attachment_ids: list[str]
    ) -> None:
        """Pin each resolvable attachment against ``schedule_id`` so the sweep
        keeps it while that message schedule is pending. Idempotent."""
        self._mark_owner_references(
            session_id, schedule_id, attachment_ids, _SCHEDULE_REFS_INDEX
        )

    def release_schedule_references(
        self, session_id: str, schedule_id: str, attachment_ids: list[str]
    ) -> None:
        """Drop ``schedule_id``'s pin from each attachment on delivery, failure,
        cancellation, or history clearing. Idempotent; never raises."""
        self._release_owner_references(
            session_id, schedule_id, attachment_ids, _SCHEDULE_REFS_INDEX
        )

    def schedule_referenced_ids(self, session_id: str) -> set[str]:
        """Attachment ids pinned by one or more message schedules in this
        session."""
        return self._owner_referenced_ids(session_id, _SCHEDULE_REFS_INDEX)

    def reconcile_schedule_references(self, live_schedule_ids: set[str]) -> int:
        """Drop pins whose schedule is not in ``live_schedule_ids``, across every
        session index. Startup repair mirroring inbox-ref reconciliation."""
        return self._reconcile_owner_references(live_schedule_ids, _SCHEDULE_REFS_INDEX)

    def mark_held_references(
        self, session_id: str, held_id: str, attachment_ids: list[str]
    ) -> None:
        """Pin each resolvable attachment against ``held_id`` so the sweep keeps
        it while that message is held. Idempotent."""
        self._mark_owner_references(
            session_id, held_id, attachment_ids, _HELD_REFS_INDEX
        )

    def release_held_references(
        self, session_id: str, held_id: str, attachment_ids: list[str]
    ) -> None:
        """Drop ``held_id``'s pin from each attachment. Idempotent; never raises."""
        self._release_owner_references(
            session_id, held_id, attachment_ids, _HELD_REFS_INDEX
        )

    def held_referenced_ids(self, session_id: str) -> set[str]:
        """Attachment ids pinned by one or more held messages in this session."""
        return self._owner_referenced_ids(session_id, _HELD_REFS_INDEX)

    def reconcile_held_references(self, live_held_ids: set[str]) -> int:
        """Drop pins whose held message is not in ``live_held_ids``, across every
        session index."""
        return self._reconcile_owner_references(live_held_ids, _HELD_REFS_INDEX)

    def _mark_owner_references(
        self, session_id: str, owner_id: str, attachment_ids: list[str], index_name: str
    ) -> None:
        ids = [
            aid
            for aid in attachment_ids
            if _ATTACHMENT_ID.fullmatch(aid)
            and self.resolve(session_id, aid) is not None
        ]
        if not ids:
            return
        session_dir = self._session_dir(session_id)
        if not session_dir.is_dir():
            return
        index = self._read_owner_refs(session_dir, index_name)
        for aid in ids:
            members = index.setdefault(aid, [])
            if owner_id not in members:
                members.append(owner_id)
        self._write_owner_refs(session_dir, index_name, index)

    def _release_owner_references(
        self, session_id: str, owner_id: str, attachment_ids: list[str], index_name: str
    ) -> None:
        ids = {aid for aid in attachment_ids if _ATTACHMENT_ID.fullmatch(aid)}
        if not ids:
            return
        session_dir = self._session_dir(session_id)
        if not session_dir.is_dir():
            return
        index = self._read_owner_refs(session_dir, index_name)
        changed = False
        for aid in ids:
            members = index.get(aid)
            if members is None or owner_id not in members:
                continue
            members.remove(owner_id)
            if not members:
                del index[aid]
            changed = True
        if changed:
            self._write_owner_refs(session_dir, index_name, index)

    def _owner_referenced_ids(self, session_id: str, index_name: str) -> set[str]:
        session_dir = self._session_dir(session_id)
        if not session_dir.is_dir():
            return set()
        return {
            aid
            for aid, members in self._read_owner_refs(session_dir, index_name).items()
            if members
        }

    def _reconcile_owner_references(
        self, live_owner_ids: set[str], index_name: str
    ) -> int:
        if not self._root.is_dir():
            return 0
        removed = 0
        for session_dir in self._root.iterdir():
            if not session_dir.is_dir():
                continue
            index = self._read_owner_refs(session_dir, index_name)
            changed = False
            for aid in list(index):
                members = index[aid]
                kept = [oid for oid in members if oid in live_owner_ids]
                if len(kept) == len(members):
                    continue
                removed += len(members) - len(kept)
                changed = True
                if kept:
                    index[aid] = kept
                else:
                    del index[aid]
            if changed:
                self._write_owner_refs(session_dir, index_name, index)
        return removed

    def _read_owner_refs(
        self, session_dir: Path, index_name: str
    ) -> dict[str, list[str]]:
        try:
            data = json.loads((session_dir / index_name).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {
            aid: [oid for oid in members if isinstance(oid, str)]
            for aid, members in data.items()
            if isinstance(aid, str) and isinstance(members, list)
        }

    def _write_owner_refs(
        self, session_dir: Path, index_name: str, index: dict[str, list[str]]
    ) -> None:
        _write_atomic(
            session_dir / index_name,
            json.dumps(index, sort_keys=True).encode("utf-8"),
        )

    def sweep(self, session_id: str, ttl_seconds: float) -> int:
        """Reap eager uploads that were never sent — blobs older than
        ``ttl_seconds`` that no sent message references and the user hasn't
        pinned. Returns the count removed. Best-effort; never raises."""
        session_dir = self._session_dir(session_id)
        if not session_dir.is_dir():
            return 0
        kept = (
            self._read_id_index(session_dir, _SENT_INDEX)
            | self._read_id_index(session_dir, _PINNED_INDEX)
            | self.inbox_referenced_ids(session_id)
            | self.schedule_referenced_ids(session_id)
            | self.held_referenced_ids(session_id)
        )
        cutoff = time.time() - ttl_seconds
        removed = 0
        for sidecar in session_dir.glob("*.json"):
            attachment_id = sidecar.stem
            if not _is_sidecar(sidecar) or attachment_id in kept:
                continue
            try:
                if sidecar.stat().st_mtime >= cutoff:
                    continue
            except OSError:
                continue
            if self.delete(session_id, attachment_id):
                removed += 1
        return removed

    def _add_to_index(
        self, session_id: str, index_name: str, attachment_ids: list[str]
    ) -> None:
        ids = [aid for aid in attachment_ids if _ATTACHMENT_ID.fullmatch(aid)]
        if not ids:
            return
        session_dir = self._session_dir(session_id)
        if not session_dir.is_dir():
            return
        with self._index_lock:
            current = self._read_id_index(session_dir, index_name)
            current.update(ids)
            self._write_id_index(session_dir, index_name, current)

    def _write_id_index(
        self, session_dir: Path, index_name: str, ids: set[str]
    ) -> None:
        _write_atomic(session_dir / index_name, json.dumps(sorted(ids)).encode("utf-8"))

    def _read_id_index(self, session_dir: Path, index_name: str) -> set[str]:
        try:
            data = json.loads((session_dir / index_name).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return set()
        return set(data) if isinstance(data, list) else set()

    def discard_files(self, session_id: str) -> None:
        """Remove every file of the session, keeping the pictures its transcript
        shows. Best-effort; never raises."""
        with suppress(OSError):
            # Sidecars last, so that one written back meanwhile finds its file gone.
            for child in sorted(
                self._session_dir(session_id).iterdir(), key=_is_sidecar
            ):
                if child.name == _PICTURES_DIR:
                    continue
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    with suppress(OSError):
                        child.unlink()

    def discard(self, session_id: str) -> None:
        """Remove a session's attachment dir. Best-effort; never raises."""
        shutil.rmtree(self._session_dir(session_id), ignore_errors=True)
