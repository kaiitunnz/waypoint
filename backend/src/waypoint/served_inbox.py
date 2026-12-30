"""Inbox items as a client gets them: the picture sizes their refs lack filled in,
without rewriting their rows.
"""

from collections.abc import Iterator, Mapping
from typing import Any

from waypoint.attachments import AttachmentStore, PictureSize
from waypoint.offload import run_read
from waypoint.schemas import (
    AttachmentKind,
    InboxAttachmentBlock,
    InboxAttachmentRef,
    InboxBlock,
    InboxItem,
    InboxListResponse,
    InboxStatus,
)
from waypoint.served_events import MAX_HEADER_READS
from waypoint.storage import Storage

type _Sizes = Mapping[tuple[str, str], PictureSize]


class ServedInbox:
    """Reads inbox items from storage as a client gets them.

    A client puts what it is given over what it holds, so an item that had to wait
    for sizes is read from storage again before it is returned.
    """

    def __init__(self, storage: Storage, attachments: AttachmentStore) -> None:
        self._storage = storage
        self._attachments = attachments

    async def get(self, item_id: str) -> InboxItem | None:
        if (item := self._storage.get_inbox_item(item_id)) is None:
            return None
        if (sizes := await self._read_sizes([item])) is None:
            return item
        current = self._storage.get_inbox_item(item_id)
        return None if current is None else _with_sizes(current, sizes)

    async def page(
        self,
        *,
        status: InboxStatus | None,
        query: str | None,
        limit: int,
        cursor: str | None,
    ) -> InboxListResponse:
        def read() -> InboxListResponse:
            items, has_more, next_cursor = self._storage.list_inbox_items(
                status=status, query=query, limit=limit, cursor=cursor
            )
            return InboxListResponse(items=items, has_more=has_more, cursor=next_cursor)

        page = read()
        if (sizes := await self._read_sizes(page.items)) is None:
            return page
        page = read()
        items = [_with_sizes(item, sizes) for item in page.items]
        return page.model_copy(update={"items": items})

    async def _read_sizes(self, items: list[InboxItem]) -> _Sizes | None:
        """The sizes of the unsized picture refs of ``items``; ``None``, with
        nothing awaited, where there are none."""
        unsized = [
            (ref.session_id, ref.attachment_id)
            for item in items
            for ref in _refs(item)
            if _is_unsized_picture(ref)
        ]
        if not unsized:
            return None
        return await run_read(
            self._attachments.picture_sizes_of, unsized, MAX_HEADER_READS
        )


def _refs(item: InboxItem) -> Iterator[InboxAttachmentRef]:
    """The item's refs, shown ones first, as header reads are bounded."""
    for block in item.blocks:
        if isinstance(block, InboxAttachmentBlock):
            yield block.ref
    for block in item.blocks:
        if block.reply is not None:
            yield from block.reply.attachments


def _is_unsized_picture(ref: InboxAttachmentRef) -> bool:
    return ref.kind == AttachmentKind.IMAGE and (
        ref.width is None or ref.height is None
    )


def _with_sizes(item: InboxItem, sizes: _Sizes) -> InboxItem:
    def sized(ref: InboxAttachmentRef) -> InboxAttachmentRef:
        size = sizes.get((ref.session_id, ref.attachment_id))
        return ref if size is None else ref.model_copy(update=size._asdict())

    def sized_block(block: InboxBlock) -> InboxBlock:
        update: dict[str, Any] = {}
        if isinstance(block, InboxAttachmentBlock):
            update["ref"] = sized(block.ref)
        if (reply := block.reply) is not None:
            refs = [sized(ref) for ref in reply.attachments]
            update["reply"] = reply.model_copy(update={"attachments": refs})
        return block.model_copy(update=update)

    blocks = [sized_block(block) for block in item.blocks]
    return item.model_copy(update={"blocks": blocks})
