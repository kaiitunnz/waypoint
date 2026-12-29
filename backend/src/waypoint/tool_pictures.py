"""Takes the pictures tool results hold out of events and keeps them as
attachments.

Each agent says where its results carry them (``ResultPictures``).
"""

import asyncio
import base64
import logging
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from waypoint.attachments import AttachmentStore, append_attachments
from waypoint.backends.base import ResultPictures
from waypoint.backends.pictures import InlinePicture, PictureSplit
from waypoint.backends.registry import BackendRegistry
from waypoint.pictures import read_picture_info
from waypoint.schemas import (
    AttachmentSpec,
    EventKind,
    EventRecord,
    EventsPageResponse,
)
from waypoint.settings import Settings
from waypoint.storage import Storage

log = logging.getLogger(__name__)


def _keeps_pictures(kind: EventKind) -> bool:
    """Whether an event's pictures become its attachments: a call that repeats its
    result's pictures only loses them."""
    return kind != EventKind.TOOL_CALL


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
        if (split := self._split(session_id, text, metadata)) is None:
            return text
        metadata.clear()
        metadata.update(split.metadata)
        if _keeps_pictures(kind):
            metadata["capture_pictures"] = [
                *metadata.get("capture_pictures", []),
                *split.pictures,
            ]
        return split.text

    async def serve(
        self, session_id: str, events: list[EventRecord]
    ) -> list[EventRecord]:
        """Stored ``events`` as a client gets them. Pictures a stored row still
        holds are saved as its attachments; the row stays as it is."""
        splits = {
            index: split
            for index, event in enumerate(events)
            if (split := self._split(session_id, event.text, event.metadata))
        }
        if not splits:
            return events

        def save_all() -> dict[int, list[AttachmentSpec]]:
            return {
                index: self.save(session_id, split.pictures)
                for index, split in splits.items()
                if _keeps_pictures(events[index].kind)
            }

        specs = await asyncio.to_thread(save_all)
        # A delete that ran meanwhile must not leave what was just written.
        if self._storage.get_session(session_id) is None:
            self._attachments.discard(session_id)
        served = list(events)
        for index, split in splits.items():
            append_attachments(split.metadata, specs.get(index, []))
            served[index] = events[index].model_copy(
                update={"text": split.text, "metadata": split.metadata}
            )
        return served

    async def serve_page(
        self, session_id: str, page: EventsPageResponse
    ) -> EventsPageResponse:
        """A page of stored events as a client gets it."""
        update: dict[str, Any] = {"events": await self.serve(session_id, page.events)}
        if page.latest_todo is not None:
            (update["latest_todo"],) = await self.serve(session_id, [page.latest_todo])
        return page.model_copy(update=update)

    def save(
        self, session_id: str, pictures: list[InlinePicture]
    ) -> list[AttachmentSpec]:
        """Save each picture, skipping one that is too large, is not base64 or
        cannot be written. Blocking."""
        max_bytes = self._settings.max_upload_bytes
        specs: list[AttachmentSpec] = []
        for picture in pictures:
            # Four characters of base64 hold three bytes.
            if len(picture.encoded) // 4 * 3 > max_bytes:
                log.warning("a picture of %s exceeds %d bytes", session_id, max_bytes)
                continue
            try:
                specs.append(
                    self._attachments.save_picture(
                        session_id,
                        encoded=picture.encoded,
                        mime=picture.mime,
                        filename=picture.filename,
                    )
                )
            except (OSError, ValueError):
                log.warning("cannot keep a picture of %s", session_id, exc_info=True)
        return specs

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

    def _split(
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
