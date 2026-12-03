import { CHANGE_LETTER_LABEL } from "@waypoint/web-core/session/changesSummary";
import type { GitBadge as Badge } from "@waypoint/web-core/workspace/gitChanges";

import { cx } from "@/lib/cx";

import styles from "./GitBadge.module.css";

// A changed file's letter, bare mono text in its kind's hue. The letter differs by kind, so colour
// is never the only signal.
export function GitBadge({ badge, className }: { badge: Badge; className?: string }) {
  return (
    <span role="img" aria-label={CHANGE_LETTER_LABEL[badge.letter]} className={cx(styles.badge, styles[badge.kind], className)}>
      {badge.letter}
    </span>
  );
}

// A folder holding changes.
export function DirtyDot({ className }: { className?: string }) {
  return <span role="img" aria-label="Has changes" className={cx(styles.dot, className)} />;
}
