"use client";

import { useRef, type PointerEvent } from "react";

import { attachmentUrl } from "@waypoint/web-core/api";
import { typeTag } from "@waypoint/web-core/attachments";
import { isPlainPrimaryClick } from "@waypoint/web-core/keyboard";
import { inboxPictures, type Picture } from "@waypoint/web-core/pictures";
import type { InboxAttachmentRef } from "@waypoint/web-core/types";

import { useTextFileLink } from "@/components/files/TextFileProvider";
import { useSessionContext } from "@/components/session/SessionContext";
import { FileName } from "@/components/ui/FileName";
import { FileThumb } from "@/components/ui/FileThumb";
import { Icon } from "@/components/ui/Icon";
import { useReveal } from "@/components/ui/Reveal";
import { pictureTriggerProps, useOpenPictures } from "@/components/viewer/PictureViewerProvider";
import face from "@/components/viewer/tile.module.css";
import { TileImage } from "@/components/viewer/TileImage";
import { cx } from "@/lib/cx";
import { useShellData } from "@/lib/shell-data";

import styles from "./InboxFiles.module.css";

const REPLY_SIDE = 72;

const refKey = (ref: InboxAttachmentRef) => `${ref.session_id}:${ref.attachment_id}`;

// A file that is not a picture. One of no known kind is tried as an image; a failed one shows the file mark.
function useFile(ref: InboxAttachmentRef) {
  const { host, token } = useShellData();
  const textLink = useTextFileLink();
  const url = attachmentUrl(host, token, ref.session_id, ref.attachment_id);
  const name = ref.filename ?? ref.attachment_id;
  return {
    url,
    name,
    preview: ref.kind == null ? url : null,
    // Null where the file does not open in place.
    text: textLink({ host, token, sessionId: ref.session_id, attachmentId: ref.attachment_id, name }),
  };
}

export function FileTile({ attachment }: { attachment: InboxAttachmentRef }) {
  const { url, name, preview, text } = useFile(attachment);
  const shown = (
    <>
      <FileThumb className={styles.thumb} src={preview} />
      <span className={styles.text}>
        <FileName name={name} className={styles.name} />
        <span className={styles.type}>{typeTag(name, false)}</span>
      </span>
    </>
  );
  const mark = <Icon name="external" size={16} />;
  // A text file opens in place, so opening it in a tab is a link of its own.
  if (text) {
    return (
      <div className={styles.tile}>
        <a className={styles.main} href={url} target="_blank" rel="noreferrer" title={name} {...text}>
          {shown}
        </a>
        <a className={styles.open} href={url} target="_blank" rel="noreferrer" aria-label={`Open ${name} in a new tab`} title="Open in new tab">
          {mark}
        </a>
      </div>
    );
  }
  return (
    <a className={styles.tile} href={url} target="_blank" rel="noreferrer" title={name}>
      {shown}
      <span className={styles.open}>{mark}</span>
    </a>
  );
}

function FileChip({ attachment }: { attachment: InboxAttachmentRef }) {
  const { url, name, preview, text } = useFile(attachment);
  return (
    <a className={styles.chip} href={url} target="_blank" rel="noreferrer" title={name} {...text}>
      <FileName name={name} />
      <FileThumb className={styles.small} src={preview} />
    </a>
  );
}

interface PictureTileLinkProps {
  picture: Picture;
  // The tile's side, in CSS px.
  side: number;
  // Sizes the tap target, which the tile fills.
  className: string;
  onView: () => void;
}

// A square picture tile, a link to its original that a plain click opens in the viewer.
export function PictureTileLink({ picture, side, className, onView }: PictureTileLinkProps) {
  const link = useRef<HTMLAnchorElement>(null);
  const reveal = useReveal(link, picture.name, { always: true });
  const { socketOpens = 0 } = useSessionContext();
  return (
    <>
      <a
        ref={link}
        href={picture.url}
        target="_blank"
        rel="noreferrer"
        className={cx(styles.target, className)}
        aria-label={`View ${picture.name}`}
        aria-haspopup="dialog"
        {...reveal.props}
        onMouseDown={pictureTriggerProps.onMouseDown}
        onPointerDown={(event: PointerEvent) => {
          reveal.props.onPointerDown(event);
          pictureTriggerProps.onPointerDown();
        }}
        onClick={(event) => {
          if (!isPlainPrimaryClick(event)) return;
          event.preventDefault();
          onView();
        }}
      >
        <span className={face.face}>
          <TileImage
            src={picture.thumbnailUrl ?? picture.url}
            fallback={picture.url}
            known={picture}
            retry={socketOpens}
            side={side}
            className={face.image}
            missing={<Icon name="file" size={20} />}
          />
        </span>
      </a>
      {reveal.tip}
    </>
  );
}

// The files of a saved or carried reply: its pictures as tiles that open the viewer, others as chips.
export function ReplyFiles({ refs }: { refs: InboxAttachmentRef[] }) {
  const { host, token } = useShellData();
  const open = useOpenPictures();
  if (refs.length === 0) return null;
  const pictures = inboxPictures(
    refs.filter((ref) => ref.kind === "image").map((ref) => ({ key: refKey(ref), ref })),
    host,
    token,
  );
  return (
    <span className={styles.chips}>
      {refs.map((ref) => {
        const key = refKey(ref);
        const at = pictures.findIndex((picture) => picture.key === key);
        return at < 0 ? (
          <FileChip key={key} attachment={ref} />
        ) : (
          <PictureTileLink key={key} picture={pictures[at]} side={REPLY_SIDE} className={styles.reply} onView={() => open(pictures, at)} />
        );
      })}
    </span>
  );
}
