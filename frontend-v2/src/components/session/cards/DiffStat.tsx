import { Fragment } from "react";

import { diffStatSides } from "@waypoint/web-core/session/diffStat";

import styles from "./DiffStat.module.css";

interface DiffStatProps {
  additions: number;
  deletions: number;
  // Wraps the counts, and is left out with them where there is nothing to show.
  className?: string;
}

// A +/− count; a side that is zero is not shown.
export function DiffStat({ additions, deletions, className }: DiffStatProps) {
  const sides = diffStatSides({ additions, deletions });
  if (sides.length === 0) return null;
  const counts = sides.map((side, index) => (
    <Fragment key={side.kind}>
      {index > 0 ? " " : null}
      <span className={side.kind === "add" ? styles.add : styles.del}>{side.text}</span>
    </Fragment>
  ));
  return className ? <span className={className}>{counts}</span> : <>{counts}</>;
}
