"use client";

import { leadLine } from "@waypoint/web-core/session/contextWatch";
import type { ContextWatchSummary } from "@waypoint/web-core/types";

import { cx } from "@/lib/cx";

import styles from "./Watch.module.css";
import { useWatchLead } from "./useWatchLead";

interface LeadProps {
  summary: ContextWatchSummary;
  // One line: a long title is cut, and the reason alerts do not arrive stays visible.
  truncate?: boolean;
}

// The lead's title, and why alerts do not reach it when they do not.
export function Lead({ summary, truncate = false }: LeadProps) {
  const { title, suffix } = leadLine(summary, useWatchLead(summary));
  return (
    <span className={cx(styles.lead, truncate && styles.truncate)}>
      <span className={styles.name}>{title}</span>
      {suffix ? <span className={styles.gone}>· {suffix}</span> : null}
    </span>
  );
}
