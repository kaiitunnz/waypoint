"use client";

import { leadLine } from "@waypoint/web-core/session/contextWatch";
import type { ContextWatchSummary } from "@waypoint/web-core/types";

import { Cut } from "@/components/ui/Reveal";
import { cx } from "@/lib/cx";

import styles from "./Watch.module.css";
import { useWatchLead } from "./useWatchLead";

interface LeadProps {
  summary: ContextWatchSummary;
  // One line, cut with a reveal; the reason alerts do not arrive stays visible after the cut.
  truncate?: boolean;
}

// The lead's title, and why alerts do not reach it when they do not. A lead that is gone is
// named by its id, a machine string.
export function Lead({ summary, truncate = false }: LeadProps) {
  const { title, machine, suffix } = leadLine(summary, useWatchLead(summary));
  return (
    <span className={cx(styles.lead, truncate && styles.truncate)}>
      {truncate ? (
        <Cut className={cx(styles.name, machine && styles.mono)} text={title} mono={machine} />
      ) : (
        <span className={cx(styles.name, styles.wrap, machine && styles.mono)}>{title}</span>
      )}
      {suffix ? <span className={styles.gone}>· {suffix}</span> : null}
    </span>
  );
}
