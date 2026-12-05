"use client";

import { watchOverview } from "@waypoint/web-core/session/contextWatch";
import type { ContextWatchSummary } from "@waypoint/web-core/types";

import { VisuallyHidden } from "@/components/ui/VisuallyHidden";
import { cx } from "@/lib/cx";

import { Lead } from "../watch/Lead";
import { WatchControls } from "../watch/WatchControls";
import type { WatchControlsApi } from "../watch/useWatchControls";
import styles from "./LimitsSection.module.css";

interface WatchRowProps {
  summary: ContextWatchSummary;
  sessionId: string;
  now: number;
  controls: WatchControlsApi;
  // Whether the Context bar precedes it.
  attached: boolean;
}

export function WatchRow({ summary, sessionId, now, controls, attached }: WatchRowProps) {
  const { state, tail } = watchOverview(summary, now);
  return (
    <li className={cx(styles.watch, attached && styles.attached)}>
      <div className={styles.watchTop}>
        <span className={styles.label}>Watch</span>
        <span className={styles.value}>
          <b className={cx(state.warn && styles.warn)}>{state.label}</b>
          {tail ? (
            <>
              <VisuallyHidden>,</VisuallyHidden>
              {` ${tail}`}
            </>
          ) : null}
        </span>
      </div>
      <div className={styles.watchLead}>
        <span className={styles.leadText}>
          <span className={styles.leadKey}>Lead</span>
          <Lead summary={summary} sessionId={sessionId} truncate />
        </span>
        <WatchControls summary={summary} controls={controls} />
      </div>
    </li>
  );
}
