import { forkOriginLines } from "@waypoint/web-core/session/fork";

import styles from "./ForkNote.module.css";

// What a fork's page says of itself: the session it came from and, under it, where it was
// cut. A failure is a sentence, and wraps whole.
export function ForkNote({ text, failed }: { text: string; failed?: boolean }) {
  const { from, detail } = failed ? { from: text, detail: null } : forkOriginLines(text);
  return (
    <div className={styles.note} role="note">
      <span className={styles.text}>
        <span className={styles.from}>{from}</span>
        {detail ? <span>{detail}</span> : null}
      </span>
    </div>
  );
}
