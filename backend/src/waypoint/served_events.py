"""Stored events as a client gets them.

A stored row is never rewritten: what it holds that a client should not get, and
what it lacks that a client needs, is put right as it is served.
"""

import asyncio
from collections.abc import Iterator, Mapping
from typing import Any, TypeGuard

from waypoint.attachments import AttachmentStore
from waypoint.schemas import AttachmentKind, EventRecord, EventsPageResponse
from waypoint.storage import Storage
from waypoint.tool_pictures import ToolPictures

# The most picture headers one response reads, which bounds what a page of many
# unsized pictures waits for. Later responses read the rest.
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
        """Stored ``events`` as a client gets them."""
        events = await self._tool_pictures.serve(session_id, events)
        return await self._size_pictures(session_id, events)

    async def serve_page(
        self, session_id: str, page: EventsPageResponse
    ) -> EventsPageResponse:
        """A page of stored events as a client gets it."""
        update: dict[str, Any] = {"events": await self.serve(session_id, page.events)}
        if page.latest_todo is not None:
            (update["latest_todo"],) = await self.serve(session_id, [page.latest_todo])
        return page.model_copy(update=update)

    async def _size_pictures(
        self, session_id: str, events: list[EventRecord]
    ) -> list[EventRecord]:
        """Name the size of each picture an event lists without one, as those stored
        before sizes were recorded are."""
        # Newest first, which is what the person sees first.
        unsized = [
            entry["id"]
            for event in reversed(events)
            for entry in _unsized_pictures(event)
        ]
        if not unsized:
            return events
        sizes = await asyncio.to_thread(
            self._attachments.picture_sizes, session_id, unsized, MAX_HEADER_READS
        )
        # A delete that ran meanwhile must not leave what was just written.
        if self._storage.get_session(session_id) is None:
            self._attachments.discard(session_id)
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


def _with_sizes(
    event: EventRecord, sizes: Mapping[str, tuple[int, int]]
) -> EventRecord:
    if not any(entry["id"] in sizes for entry in _unsized_pictures(event)):
        return event
    attachments = [
        (
            {**entry, "width": sizes[entry["id"]][0], "height": sizes[entry["id"]][1]}
            if _is_unsized_picture(entry) and entry["id"] in sizes
            else entry
        )
        for entry in event.metadata["attachments"]
    ]
    return event.model_copy(
        update={"metadata": {**event.metadata, "attachments": attachments}}
    )
