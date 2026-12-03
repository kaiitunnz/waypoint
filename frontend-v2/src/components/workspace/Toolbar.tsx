import type { ReactNode } from "react";

import styles from "./Toolbar.module.css";

// The row under the preview header: the mode toggle and facts on the left, the view's controls on the right.
export function Toolbar({ children, end }: { children?: ReactNode; end?: ReactNode }) {
  return (
    <div className={styles.toolbar}>
      <div className={styles.start}>{children}</div>
      {end ? <div className={styles.end}>{end}</div> : null}
    </div>
  );
}
