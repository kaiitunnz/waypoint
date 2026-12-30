import type { ScreenHeading as Heading } from "@waypoint/web-core/session/screenChrome";

import styles from "./ScreenHeading.module.css";

// The name of a screen that is a page of its own, in the title's place: it is not renamed and
// does not switch sessions.
export function ScreenHeading({ mark, title }: Heading) {
  return (
    <h1 className={styles.heading}>
      <span className={styles.mark} aria-hidden="true">
        {mark}
      </span>
      <span className={styles.title}>{title}</span>
    </h1>
  );
}
