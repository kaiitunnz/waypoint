import type { ReactNode } from "react";

import type { FixedHeading } from "@waypoint/web-core/session/screenChrome";

import styles from "./ScreenHeading.module.css";

interface ScreenHeadingProps extends FixedHeading {
  // The header's own title style.
  nameClass: string;
  // Sits right after the title, such as the server button.
  extra?: ReactNode;
}

export function ScreenHeading({ mark, title, nameClass, extra }: ScreenHeadingProps) {
  const heading = (
    <h1 className={styles.heading}>
      <span className={styles.mark} aria-hidden="true">
        {mark}
      </span>
      <span className={nameClass}>{title}</span>
    </h1>
  );
  if (!extra) return heading;
  return (
    <div className={styles.row}>
      {heading}
      {extra}
    </div>
  );
}
