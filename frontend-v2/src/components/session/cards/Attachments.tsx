"use client";

import { attachmentUrl } from "@waypoint/web-core/api";
import { formatFileSize } from "@waypoint/web-core/attachments";
import { isPlainPrimaryClick } from "@waypoint/web-core/keyboard";
import { attachmentPictures } from "@waypoint/web-core/pictures";
import type { AttachmentSpec } from "@waypoint/web-core/types";

import { FileName } from "@/components/ui/FileName";
import { FileThumb } from "@/components/ui/FileThumb";
import { pictureTriggerProps, useOpenPictures } from "@/components/viewer/PictureViewerProvider";

import { useSessionContext } from "../SessionContext";
import styles from "./Attachments.module.css";

function AttachmentCard({ spec, url, onView }: { spec: AttachmentSpec; url: string; onView?: () => void }) {
  return (
    <a
      href={url}
      target="_blank"
      rel="noreferrer"
      className={styles.card}
      title={spec.filename}
      aria-haspopup={onView ? "dialog" : undefined}
      {...(onView ? pictureTriggerProps : {})}
      onClick={
        onView &&
        ((event) => {
          if (!isPlainPrimaryClick(event)) return;
          event.preventDefault();
          onView();
        })
      }
    >
      <FileThumb className={styles.thumb} src={spec.kind === "image" ? url : null} alt={spec.filename} mark="▤" />
      <span className={styles.text}>
        <FileName name={spec.filename} className={styles.name} />
        <span className={styles.size}>{formatFileSize(spec.size)}</span>
      </span>
    </a>
  );
}

// `caption` is the text the files were sent with.
export function Attachments({ specs, caption }: { specs: AttachmentSpec[]; caption?: string }) {
  const { host, token, sessionId } = useSessionContext();
  const open = useOpenPictures();
  if (specs.length === 0) return null;
  const view = (id: string) => {
    // The card shows the original, which the viewer draws at once.
    const pictures = attachmentPictures(specs, host, token, sessionId).map((picture) => ({ ...picture, previewUrl: picture.url, caption }));
    open(pictures, pictures.findIndex((picture) => picture.key === id));
  };
  return (
    <div className={styles.list}>
      {specs.map((spec) => (
        <AttachmentCard
          key={spec.id}
          spec={spec}
          url={attachmentUrl(host, token, sessionId, spec.id)}
          onView={spec.kind === "image" ? () => view(spec.id) : undefined}
        />
      ))}
    </div>
  );
}
