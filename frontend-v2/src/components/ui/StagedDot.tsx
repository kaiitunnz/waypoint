import { cx } from "@/lib/cx";

import styles from "./StagedDot.module.css";

// Marks a value that is changed and not yet applied. The caller spaces it from its label.
export function StagedDot({ className }: { className?: string }) {
  return <i className={cx(styles.dot, className)} role="img" aria-label="Changed" />;
}
