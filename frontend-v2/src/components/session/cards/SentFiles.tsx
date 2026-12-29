"use client";

import { attachmentSpecsFor, splitImages } from "@waypoint/web-core/attachments";
import { pictureSize } from "@waypoint/web-core/pictures";
import { sendUserFileInput } from "@waypoint/web-core/session/cardText";
import { pictureBox, pictureGrid } from "@waypoint/web-core/session/pictureLayout";
import type { EventRecord } from "@waypoint/web-core/types";
import { splitPath } from "@waypoint/web-core/workspacePaths";

import { ActionChip } from "@/components/ui/ActionChip";
import { VisuallyHidden } from "@/components/ui/VisuallyHidden";
import { usePhoneLayout } from "@/lib/layout";

import { useSessionContext } from "../SessionContext";
import { Attachments } from "./Attachments";
import { EventTime } from "./EventTime";
import { Pictures } from "./Pictures";
import styles from "./SentFiles.module.css";

// The narrowest the line of a caption and its time is, under a narrow picture.
const LINE_WIDTH = 270;

// Files an agent sent. With a picture among them there is no card: the pictures, the other files,
// then the caption and time.
export function SentFiles({ event }: { event: EventRecord }) {
  const { openFiles } = useSessionContext();
  const phone = usePhoneLayout();
  const specs = attachmentSpecsFor(event);
  const { images, files: others } = splitImages(specs);
  const { files, caption } = sendUserFileInput(event);
  const count = specs.length || files.length;
  const sent = `Sent you ${count} file${count === 1 ? "" : "s"}`;
  if (images.length > 0) {
    const span =
      images.length === 1 ? pictureBox(pictureSize(images[0]), "agent", phone).width : pictureGrid(images.length, "agent", phone).width;
    return (
      <div className={styles.post}>
        <VisuallyHidden>{sent}</VisuallyHidden>
        <Pictures specs={images} place="agent" caption={caption ?? undefined} />
        <Attachments specs={others} />
        <div className={styles.line} style={{ width: `min(100%, ${Math.max(span, LINE_WIDTH)}px)` }}>
          <p className={styles.said}>{caption}</p>
          <EventTime ts={event.ts} className={styles.stamp} />
        </div>
      </div>
    );
  }
  return (
    <div className={styles.card}>
      <div className={styles.head}>
        <span className={styles.glyph} aria-hidden="true">
          ↧
        </span>
        <span className={styles.title}>{sent}</span>
        <EventTime ts={event.ts} className={styles.time} />
      </div>
      {caption ? <p className={styles.caption}>{caption}</p> : null}
      {specs.length > 0 ? (
        <Attachments specs={specs} />
      ) : (
        <ul className={styles.names}>
          {files.map((path, index) => (
            <li key={`${path}-${index}`}>{splitPath(path).base || path}</li>
          ))}
        </ul>
      )}
      {openFiles ? (
        <div className={styles.open}>
          <ActionChip icon="files" onClick={openFiles}>
            Open files
          </ActionChip>
        </div>
      ) : null}
    </div>
  );
}
