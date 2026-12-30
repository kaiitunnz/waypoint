"""Inbox items as a client gets them: the picture sizes their refs lack filled in,
without rewriting their rows.
"""

import asyncio
from collections.abc import Iterator, Mapping
from typing import Any

from waypoint.attachments import AttachmentStore, PictureSize
from waypoint.schemas import (
    AttachmentKind,
    InboxAttachmentBlock,
    InboxAttachmentRef,
    InboxBlock,
    InboxItem,
)
from waypoint.served_events import MAX_HEADER_READS

Sizes = Mapping[tuple[str, str], PictureSize]


class ServedInbox:
    def __init__(self, attachments: AttachmentStore) -> None:
        self._attachments = attachments

    async def sizes(self, items: list[InboxItem]) -> Sizes | None:
        """The sizes the files give for the picture refs of ``items`` that have
        none. ``None`` where no ref is without one: only then has nothing been
        awaited, so otherwise what the caller read may have changed."""
        unsized = [
            (ref.session_id, ref.attachment_id)
            for item in items
            for ref in _refs(item)
            if _is_unsized_picture(ref)
        ]
        if not unsized:
            return None
        return await asyncio.to_thread(
            self._attachments.picture_sizes_of, unsized, MAX_HEADER_READS
        )

    def apply(self, item: InboxItem, sizes: Sizes | None) -> InboxItem:
        """``item`` with ``sizes`` on the refs that have none."""
        return _with_sizes(item, sizes) if sizes else item


def _refs(item: InboxItem) -> Iterator[InboxAttachmentRef]:
    """The item's refs, the ones it shows before the ones replied with."""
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


def _with_sizes(item: InboxItem, sizes: Sizes) -> InboxItem:
    def sized(ref: InboxAttachmentRef) -> InboxAttachmentRef:
        size = sizes.get((ref.session_id, ref.attachment_id))
        if size is None or not _is_unsized_picture(ref):
            return ref
        return ref.model_copy(update=size._asdict())

    def sized_block(block: InboxBlock) -> InboxBlock:
        update: dict[str, Any] = {}
        if isinstance(block, InboxAttachmentBlock):
            if (ref := sized(block.ref)) is not block.ref:
                update["ref"] = ref
        if block.reply is not None:
            refs = [sized(ref) for ref in block.reply.attachments]
            if any(
                new is not old
                for new, old in zip(refs, block.reply.attachments, strict=True)
            ):
                update["reply"] = block.reply.model_copy(update={"attachments": refs})
        return block.model_copy(update=update) if update else block

    blocks = [sized_block(block) for block in item.blocks]
    if all(new is old for new, old in zip(blocks, item.blocks, strict=True)):
        return item
    return item.model_copy(update={"blocks": blocks})
