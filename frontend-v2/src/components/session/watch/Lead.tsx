"use client";

import { leadLine } from "@waypoint/web-core/session/contextWatch";
import type { ContextWatchSummary } from "@waypoint/web-core/types";

import { FileName } from "@/components/ui/FileName";
import { Cut } from "@/components/ui/Reveal";
import { cx } from "@/lib/cx";

import styles from "./Watch.module.css";
import { useWatchLead } from "./useWatchLead";

// A session id differs from the next one in its last characters, so those stay when it is cut.
const ID_TAIL = 8;

interface LeadProps {
  summary: ContextWatchSummary;
  // The watched session, which can be its own lead.
  sessionId: string | null;
  // One line, cut with a reveal; the reason alerts do not arrive stays visible after the cut.
  truncate?: boolean;
}

// The lead's title, and why alerts do not reach it when they do not.
export function Lead({ summary, sessionId, truncate = false }: LeadProps) {
  const { title, machine, suffix } = leadLine(summary, useWatchLead(summary, sessionId), sessionId);
  return (
    <span className={cx(styles.lead, truncate && styles.truncate)}>
      {truncate ? (
        <Cut className={cx(styles.name, machine && "mono")} text={title} mono={machine}>
          {machine ? <FileName name={title} keep={ID_TAIL} /> : undefined}
        </Cut>
      ) : (
        <span className={cx(styles.name, styles.wrap, machine && "mono")}>{title}</span>
      )}
      {suffix ? <span className={styles.gone}>· {suffix}</span> : null}
    </span>
  );
}
