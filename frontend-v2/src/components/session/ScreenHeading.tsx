import type { FixedHeading } from "@waypoint/web-core/session/screenChrome";

import styles from "./ScreenHeading.module.css";

interface ScreenHeadingProps extends FixedHeading {
  // The header's own title style.
  nameClass: string;
}

export function ScreenHeading({ mark, title, nameClass }: ScreenHeadingProps) {
  return (
    <h1 className={styles.heading}>
      <span className={styles.mark} aria-hidden="true">
        {mark}
      </span>
      <span className={nameClass}>{title}</span>
    </h1>
  );
}
