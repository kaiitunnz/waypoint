import type { ReactNode } from "react";

import styles from "./CardHeading.module.css";

export function CardHeading({ children }: { children: ReactNode }) {
  return <h4 className={styles.heading}>{children}</h4>;
}
