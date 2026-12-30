"use client";

import { useEffect, useId, useRef } from "react";
import { flushSync } from "react-dom";

import { useElementFileDrop } from "@waypoint/web-core/hooks/useElementFileDrop";
import { useInboxBlock, type InboxBlockController } from "@waypoint/web-core/hooks/useInboxBlock";
import { blockEditLabel } from "@waypoint/web-core/inbox";
import { attachmentPictures, refSpec } from "@waypoint/web-core/pictures";
import { revealRegionProps } from "@waypoint/web-core/revealField";
import { PICTURE_GAP, pictureGrid, type PictureGrid } from "@waypoint/web-core/session/pictureLayout";
import type { InboxAttachmentBlock, InboxItem } from "@waypoint/web-core/types";

import { loneFrame, PictureLink, squareClassName, squareSide } from "@/components/session/cards/Pictures";
import { Button } from "@/components/ui/Button";
import { cx } from "@/lib/cx";
import { usePhoneLayout } from "@/lib/layout";
import { useShellData } from "@/lib/shell-data";

import { ReplyEcho, ReplyEditor, replyKeyDown } from "./InboxBlock";
import { PictureTileLink } from "./InboxFiles";
import styles from "./InboxPictures.module.css";

const ROW_SIDE = 40;

interface PictureBlockProps {
  item: InboxItem;
  block: InboxAttachmentBlock;
  // Null for a picture alone, which stands in a box of its own shape.
  grid: PictureGrid | null;
  column: number;
  phone: boolean;
  onView: (blockId: string) => void;
  onShown: (blockId: string, url: string | null) => void;
}

// One picture block as two items of the pictures' grid: the picture with its Reply, and below every
// picture its reply or the editor for one.
function PictureBlock({ item, block, grid, column, phone, onView, onShown }: PictureBlockProps) {
  const { host, token } = useShellData();
  const controller = useInboxBlock({ host, token, item, block });
  const { dragActive, dropProps } = useElementFileDrop(controller.editing, controller.attachments.addFiles);
  const spec = refSpec(block.ref);
  const session = block.ref.session_id;
  const rowId = useId();
  const row = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  // Whether the focus was in the row as it was saved or cancelled, which drops it.
  const hadFocus = useRef(false);
  const hasRow = controller.editing || block.reply !== null;
  const frame = grid
    ? { frame: { side: grid.side, more: 0 }, className: squareClassName("agent"), style: {} }
    : loneFrame(spec, "agent", phone);
  const remember = () => {
    hadFocus.current = row.current?.contains(document.activeElement) ?? false;
  };
  const reply: InboxBlockController = {
    ...controller,
    cancel: () => {
      remember();
      controller.cancel();
    },
    save: () => {
      remember();
      return controller.save();
    },
  };

  useEffect(() => {
    if (controller.editing || !hadFocus.current) return;
    hadFocus.current = false;
    const active = document.activeElement;
    if (!active || active === document.body || row.current?.contains(active)) button.current?.focus({ preventScroll: true });
  }, [controller.editing]);

  // Inside the tap: iOS raises the keyboard only for a focus made there.
  const openReply = () => {
    if (!controller.editing) flushSync(controller.startEdit);
    row.current?.querySelector("textarea")?.focus({ preventScroll: true });
    row.current?.scrollIntoView({ block: "nearest" });
  };

  const label = blockEditLabel(block);
  const picture = attachmentPictures([spec], host, token, session)[0];
  return (
    <>
      <div
        className={cx(styles.cell, grid && controller.editing && styles.marked, dragActive && styles.drop)}
        style={{ gridColumnStart: column }}
        {...dropProps}
      >
        <PictureLink spec={spec} sessionId={session} {...frame} onView={() => onView(block.id)} onShown={(url) => onShown(block.id, url)} />
        <Button
          ref={button}
          variant="text"
          size="sm"
          className={styles.answer}
          aria-label={`${label === "Reply" ? "Reply to" : "Edit reply to"} ${spec.filename}`}
          aria-expanded={controller.editing}
          aria-controls={hasRow ? rowId : undefined}
          onClick={openReply}
        >
          {label}
        </Button>
      </div>
      {hasRow ? (
        <div
          id={rowId}
          ref={row}
          className={cx(styles.row, dragActive && styles.drop)}
          onKeyDown={(event) => replyKeyDown(reply)(event)}
          {...dropProps}
          {...revealRegionProps}
        >
          {grid ? <PictureTileLink picture={picture} side={ROW_SIDE} className={styles.tile} onView={() => onView(block.id)} /> : null}
          <div className={styles.reply}>
            {controller.editing ? (
              <ReplyEditor block={block} controller={reply} />
            ) : block.reply ? (
              <ReplyEcho reply={block.reply} className={styles.echo} />
            ) : null}
          </div>
        </div>
      ) : null}
    </>
  );
}

interface InboxPicturesProps {
  item: InboxItem;
  // The group's picture blocks, in order.
  blocks: InboxAttachmentBlock[];
  onView: (blockId: string) => void;
  onShown: (blockId: string, url: string | null) => void;
}

// A group's pictures as the transcript draws them: one in a box of its shape, several in squares.
export function InboxPictures({ item, blocks, onView, onShown }: InboxPicturesProps) {
  const phone = usePhoneLayout();
  const grid = blocks.length > 1 ? pictureGrid(blocks.length, "agent", phone) : null;
  // The last track takes what the squares leave, so a reply below them has the column's width.
  const columns = grid ? `repeat(${grid.columns}, minmax(0, ${squareSide(grid)})) minmax(0, 1fr)` : "minmax(0, 1fr)";
  return (
    <div className={styles.pictures} style={{ gridTemplateColumns: columns, columnGap: PICTURE_GAP }}>
      {blocks.map((block, index) => (
        <PictureBlock
          key={block.id}
          item={item}
          block={block}
          grid={grid}
          column={grid ? (index % grid.columns) + 1 : 1}
          phone={phone}
          onView={onView}
          onShown={onShown}
        />
      ))}
    </div>
  );
}
