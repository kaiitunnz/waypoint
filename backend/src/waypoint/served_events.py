"""Stored events as a client gets them: tool result pictures taken out and missing
picture sizes filled in, without rewriting their rows.
"""

from collections.abc import Iterator, Mapping
from typing import Any, TypeGuard

from waypoint.attachments import AttachmentStore, PictureSize
from waypoint.offload import run_read
from waypoint.schemas import AttachmentKind, EventRecord, EventsPageResponse
from waypoint.storage import Storage
from waypoint.tool_pictures import ToolPictures

# Bounds what a page of unsized pictures waits for; later responses read the rest.
MAX_HEADER_READS = 100


class ServedEvents:
    def __init__(
        self,
        storage: Storage,
        tool_pictures: ToolPictures,
        attachments: AttachmentStore,
    ) -> None:
        self._storage = storage
        self._tool_pictures = tool_pictures
        self._attachments = attachments

    async def serve(
        self, session_id: str, events: list[EventRecord]
    ) -> list[EventRecord]:
        served = await self._tool_pictures.serve(session_id, events)
        served = await self._size_pictures(session_id, served)
        # A delete that ran meanwhile must not leave what was just written.
        if served is not events and self._storage.get_session(session_id) is None:
            self._attachments.discard(session_id)
        return served

    async def serve_page(
        self, session_id: str, page: EventsPageResponse
    ) -> EventsPageResponse:
        update: dict[str, Any] = {"events": await self.serve(session_id, page.events)}
        if page.latest_todo is not None:
            (update["latest_todo"],) = await self.serve(session_id, [page.latest_todo])
        return page.model_copy(update=update)

    async def _size_pictures(
        self, session_id: str, events: list[EventRecord]
    ) -> list[EventRecord]:
        """Fill in the size of each listed picture that has none."""
        # Newest first, which is what the person sees first.
        unsized = [
            entry["id"]
            for event in reversed(events)
            for entry in _unsized_pictures(event)
        ]
        if not unsized:
            return events
        sizes = await run_read(
            self._attachments.picture_sizes, session_id, unsized, MAX_HEADER_READS
        )
        return [_with_sizes(event, sizes) for event in events]


def _is_unsized_picture(entry: Any) -> TypeGuard[dict[str, Any]]:
    return (
        isinstance(entry, dict)
        and entry.get("kind") == AttachmentKind.IMAGE
        and isinstance(entry.get("id"), str)
        and (entry.get("width") is None or entry.get("height") is None)
    )


def _unsized_pictures(event: EventRecord) -> Iterator[dict[str, Any]]:
    # What an event stores need not be a list of specs.
    if isinstance(listed := event.metadata.get("attachments"), list):
        yield from filter(_is_unsized_picture, listed)


def _with_sizes(event: EventRecord, sizes: Mapping[str, PictureSize]) -> EventRecord:
    if not any(entry["id"] in sizes for entry in _unsized_pictures(event)):
        return event
    attachments = [
        (
            {**entry, **sizes[entry["id"]]._asdict()}
            if _is_unsized_picture(entry) and entry["id"] in sizes
            else entry
        )
        for entry in event.metadata["attachments"]
    ]
    return event.model_copy(
        update={"metadata": {**event.metadata, "attachments": attachments}}
    )
