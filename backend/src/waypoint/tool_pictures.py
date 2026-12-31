"""Takes the pictures tool results hold out of events and keeps them as
attachments.

Each agent says where its results carry them (``ResultPictures``).
"""

import base64
import logging
from collections.abc import Iterable, Sequence
from enum import StrEnum
from pathlib import Path
from typing import Any

from waypoint.attachments import AttachmentStore, append_attachments, picture_id
from waypoint.backends.base import ResultPictures
from waypoint.backends.pictures import InlinePicture, PictureSplit
from waypoint.backends.registry import BackendRegistry
from waypoint.offload import run_read
from waypoint.pictures import read_picture_info
from waypoint.schemas import (
    AttachmentSpec,
    EventKind,
    EventRecord,
)
from waypoint.settings import Settings
from waypoint.storage import Storage

log = logging.getLogger(__name__)

# A server whose ``/health`` lacks this may not serve a picture from the files
# ``maintenance clean-history`` moves it to.
KEEPS_TOOL_PICTURES_HEALTH_KEY = "keeps_tool_pictures"


class PictureSkip(StrEnum):
    """Why a picture is not kept."""

    TOO_LARGE = "too large"
    UNREADABLE = "not base64"
    UNWRITABLE = "not writable"


def keeps_pictures(kind: EventKind) -> bool:
    """Whether an event's pictures become its attachments: a call that repeats its
    result's pictures only loses them."""
    return kind != EventKind.TOOL_CALL


def served_metadata(
    split: PictureSplit, specs: Sequence[AttachmentSpec]
) -> dict[str, Any]:
    """The metadata a client gets for an event whose pictures were saved."""
    metadata = dict(split.metadata)
    append_attachments(metadata, specs)
    return metadata


class ToolPictures:
    def __init__(
        self,
        storage: Storage,
        registry: BackendRegistry,
        attachments: AttachmentStore,
        settings: Settings,
    ) -> None:
        self._storage = storage
        self._registry = registry
        self._attachments = attachments
        self._settings = settings
        # Each session's agent, where its tool results can hold pictures.
        self._readers: dict[str, ResultPictures | None] = {}

    def forget(self, session_id: str) -> None:
        self._readers.pop(session_id, None)

    def take(
        self,
        session_id: str,
        kind: EventKind,
        text: str,
        metadata: dict[str, Any],
    ) -> str:
        """Take the pictures out of a new event, leaving a result's under
        ``capture_pictures`` for its sink, and return the event's text."""
        if (split := self.split(session_id, text, metadata)) is None:
            return text
        metadata.clear()
        metadata.update(split.metadata)
        if keeps_pictures(kind):
            metadata["capture_pictures"] = [
                *metadata.get("capture_pictures", []),
                *split.pictures,
            ]
        return split.text

    async def serve(
        self, session_id: str, events: list[EventRecord]
    ) -> list[EventRecord]:
        """Stored ``events`` without the pictures their tool results hold. Pictures
        a stored row still holds are saved as its attachments; the row stays as it
        is."""
        splits = {
            index: split
            for index, event in enumerate(events)
            if (split := self.split(session_id, event.text, event.metadata))
        }
        if not splits:
            return events

        def save_all() -> dict[int, list[AttachmentSpec]]:
            return {
                index: self.save(session_id, split.pictures)
                for index, split in splits.items()
                if keeps_pictures(events[index].kind)
            }

        specs = await run_read(save_all)
        served = list(events)
        for index, split in splits.items():
            metadata = served_metadata(split, specs.get(index, []))
            served[index] = events[index].model_copy(
                update={"text": split.text, "metadata": metadata}
            )
        return served

    def save(
        self, session_id: str, pictures: list[InlinePicture]
    ) -> list[AttachmentSpec]:
        """Save each picture, skipping one that is too large, is not base64 or
        cannot be written. Blocking."""
        return [
            kept[0]
            for picture in pictures
            if not isinstance(kept := self.keep(session_id, picture), PictureSkip)
        ]

    def keep(
        self, session_id: str, picture: InlinePicture
    ) -> tuple[AttachmentSpec, bool] | PictureSkip:
        """Save one picture, giving its spec and whether it was stored already, or
        say why it is not kept. Blocking."""
        if self._too_large(picture):
            log.warning(
                "a picture of %s exceeds %d bytes",
                session_id,
                self._settings.max_upload_bytes,
            )
            return PictureSkip.TOO_LARGE
        try:
            if resolved := self._attachments.resolve(
                session_id, picture_id(picture.encoded)
            ):
                return resolved[0], True
            spec = self._attachments.save_picture(
                session_id,
                encoded=picture.encoded,
                mime=picture.mime,
                filename=picture.filename,
            )
            return spec, False
        except ValueError as error:
            log.warning("cannot keep a picture of %s: %s", session_id, error)
            return PictureSkip.UNREADABLE
        except OSError as error:
            log.warning("cannot keep a picture of %s: %s", session_id, error)
            return PictureSkip.UNWRITABLE

    def preview(
        self, session_id: str, picture: InlinePicture
    ) -> tuple[AttachmentSpec, bool] | PictureSkip:
        """What ``keep`` would return, and whether the picture is stored already,
        writing nothing. It cannot tell that a folder is not writable."""
        if self._too_large(picture):
            return PictureSkip.TOO_LARGE
        try:
            return self._attachments.preview_picture(
                session_id,
                encoded=picture.encoded,
                mime=picture.mime,
                filename=picture.filename,
            )
        except ValueError:
            return PictureSkip.UNREADABLE
        except OSError:
            return PictureSkip.UNWRITABLE

    def _too_large(self, picture: InlinePicture) -> bool:
        # Four characters of base64 hold three bytes.
        return len(picture.encoded) // 4 * 3 > self._settings.max_upload_bytes

    def save_files(
        self, session_id: str, paths: Iterable[Path]
    ) -> list[AttachmentSpec]:
        """Save those of ``paths`` that read as pictures. Blocking."""
        pictures: list[InlinePicture] = []
        for path in paths:
            try:
                data = path.read_bytes()
            except OSError:
                log.warning("cannot read %s", path, exc_info=True)
                continue
            if info := read_picture_info(data):
                encoded = base64.b64encode(data).decode("ascii")
                pictures.append(InlinePicture(encoded, info.mime, path.name))
        return self.save(session_id, pictures)

    def split(
        self, session_id: str, text: str, metadata: dict[str, Any]
    ) -> PictureSplit | None:
        """An event with the pictures its agent's tool results hold taken out."""
        if "payload" not in metadata:
            return None
        if session_id not in self._readers:
            if (session := self._storage.get_session(session_id)) is None:
                return None
            try:
                agent = self._registry.get(session.backend)
            except KeyError:
                return None
            self._readers[session_id] = (
                agent if isinstance(agent, ResultPictures) else None
            )
        if (reader := self._readers[session_id]) is None:
            return None
        try:
            return reader.split_result_pictures(text, metadata)
        except Exception:
            # The event is worth more than its pictures.
            log.warning("cannot read an event of %s", session_id, exc_info=True)
            return None
