"use client";

import { watchOverview } from "@waypoint/web-core/session/contextWatch";
import type { ContextWatchSummary } from "@waypoint/web-core/types";

import { cx } from "@/lib/cx";

import { Lead } from "../watch/Lead";
import { WatchControls } from "../watch/WatchControls";
import type { WatchControlsApi } from "../watch/useWatchControls";
import styles from "./LimitsSection.module.css";

interface WatchRowProps {
  summary: ContextWatchSummary;
  now: number;
  controls: WatchControlsApi;
  // It follows the Context bar, which it belongs to, so it sits closer to it.
  attached: boolean;
}

// What the context watch is doing, who leads it, and the means to hold or stop it.
export function WatchRow({ summary, now, controls, attached }: WatchRowProps) {
  const { state, tail } = watchOverview(summary, now);
  return (
    <li className={cx(styles.watch, attached && styles.attached)}>
      <div className={styles.watchTop}>
        <span className={styles.label}>Watch</span>
        <span className={styles.value}>
          <b className={cx(state.warn && styles.warn)}>{state.label}</b>
          {tail ? ` ${tail}` : null}
        </span>
      </div>
      <div className={styles.watchLead}>
        <span className={styles.leadText}>
          <span className={styles.leadKey}>Lead</span>
          <Lead summary={summary} truncate />
        </span>
        <WatchControls summary={summary} controls={controls} />
      </div>
    </li>
  );
}
