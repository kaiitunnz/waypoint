import { attachmentSpecsFor, splitImages } from "@waypoint/web-core/attachments";
import type { EventRecord } from "@waypoint/web-core/types";

import { Attachments } from "./Attachments";
import { CopyButton } from "./CopyButton";
import { EventTime } from "./EventTime";
import { FoldedText } from "./FoldedText";
import styles from "./HeuristicCard.module.css";
import { Pictures } from "./Pictures";

// An event of a kind with no card of its own, such as raw terminal output.
export function HeuristicCard({ event }: { event: EventRecord }) {
  const { images, others } = splitImages(attachmentSpecsFor(event));
  return (
    <div className={styles.card}>
      <div className={styles.head}>
        <span className={styles.kind}>{event.kind.replaceAll("_", " ")}</span>
        <EventTime ts={event.ts} className={styles.time} />
        <CopyButton text={event.text} />
      </div>
      <FoldedText text={event.text} className={styles.text} />
      {images.length > 0 ? (
        <div className={styles.pictures}>
          <Pictures specs={images} place="tool" />
        </div>
      ) : null}
      <Attachments specs={others} />
    </div>
  );
}
