"use client";

import { useRef, type PointerEvent } from "react";

import type { PendingAttachment } from "@waypoint/web-core/hooks/useAttachments";

import { Icon } from "@/components/ui/Icon";
import { useReveal } from "@/components/ui/Reveal";
import { pictureTriggerProps } from "@/components/viewer/PictureViewerProvider";
import { TileImage } from "@/components/viewer/TileImage";
import { cx } from "@/lib/cx";

import styles from "./PictureTile.module.css";

const SIDE = 72;

interface PictureTileProps {
  item: PendingAttachment;
  onView: () => void;
  onRemove: (localId: string) => void;
  onRetry: (localId: string) => void;
  // True while a send holds the files.
  locked: boolean;
}

// One picture in the message box. A tap views it, or retries an upload that failed; its name, and why
// it failed, show on hover and on a long press.
export function PictureTile({ item, onView, onRemove, onRetry, locked }: PictureTileProps) {
  const failed = item.status === "error";
  const uploading = item.status === "uploading";
  const name = item.referenced ? `${item.name} (linked)` : item.name;
  const why = failed ? `Upload failed: ${item.error ?? "no reason given"}` : null;
  const open = useRef<HTMLButtonElement>(null);
  const reveal = useReveal(open, why ? `${name}. ${why}` : name, { always: true });
  const label = why ? `Retry ${name}. ${why}` : `View ${name}${uploading ? ", uploading" : ""}`;
  const source = item.previewUrl ?? "";
  return (
    <li className={cx(styles.tile, failed && styles.failed, (failed || uploading) && styles.dim)}>
      <button
        ref={open}
        type="button"
        className={styles.open}
        aria-label={label}
        aria-haspopup={failed ? undefined : "dialog"}
        aria-disabled={(failed && locked) || undefined}
        {...reveal.props}
        onMouseDown={pictureTriggerProps.onMouseDown}
        onPointerDown={(event: PointerEvent) => {
          reveal.props.onPointerDown(event);
          pictureTriggerProps.onPointerDown();
        }}
        onClick={() => {
          if (!failed) onView();
          else if (!locked) onRetry(item.localId);
        }}
      >
        <TileImage
          src={item.thumbnailUrl ?? source}
          fallback={source}
          known={item.spec}
          side={SIDE}
          className={styles.image}
          missing={<Icon name="file" size={20} />}
        />
        {uploading ? <span className={styles.ring} aria-hidden="true" /> : null}
        {failed ? (
          <span className={styles.retry} aria-hidden="true">
            <Icon name="refresh" size={22} />
          </span>
        ) : null}
      </button>
      <button type="button" className={styles.remove} aria-label={`Remove ${item.name}`} disabled={locked} onClick={() => onRemove(item.localId)}>
        <span className={styles.cross}>
          <Icon name="close" size={12} />
        </span>
      </button>
      {reveal.tip}
    </li>
  );
}
