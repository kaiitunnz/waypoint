"use client";

import { watchDetail } from "@waypoint/web-core/session/contextWatch";
import type { ContextWatchSummary } from "@waypoint/web-core/types";

import { Lead } from "@/components/session/watch/Lead";
import { WatchControls } from "@/components/session/watch/WatchControls";
import type { WatchControlsApi } from "@/components/session/watch/useWatchControls";
import { cx } from "@/lib/cx";

import styles from "./Usage.module.css";

interface WatchBlockProps {
  summary: ContextWatchSummary;
  now: number;
  controls: WatchControlsApi;
}

// The context watch beside the window it watches: its state, what that means, who
// leads it, and the means to hold or stop it.
export function WatchBlock({ summary, now, controls }: WatchBlockProps) {
  const detail = watchDetail(summary, now);
  return (
    <section className={styles.block}>
      <header className={styles.head}>
        <h3>Context watch</h3>
        <WatchControls summary={summary} controls={controls} />
      </header>
      <p className={styles.line}>
        <span className={cx(styles.watchState, detail.state.warn && styles.partial)}>
          {detail.threshold ? `${detail.state.label} ${detail.threshold}` : detail.state.label}
        </span>
        {detail.when ? <span className={styles.watchWhen}>{detail.when}</span> : null}
      </p>
      {detail.gloss ? <p className={styles.muted}>{detail.gloss}</p> : null}
      <dl className={cx(styles.meta, styles.watchMeta)}>
        <div>
          <dt>Lead</dt>
          <dd>
            <Lead summary={summary} />
          </dd>
        </div>
        <div>
          <dt>Alerts at</dt>
          <dd>{detail.alertsAt}</dd>
        </div>
        {detail.lastAlert ? (
          <div>
            <dt>Last alert</dt>
            <dd>{detail.lastAlert}</dd>
          </div>
        ) : null}
        {detail.notes ? (
          <div className={styles.full}>
            <dt>Notes</dt>
            <dd className={styles.code}>{detail.notes}</dd>
          </div>
        ) : null}
        {detail.prompts.length > 0 ? (
          <div className={styles.full}>
            <dt>Custom prompts</dt>
            <dd className={styles.code}>{detail.prompts.join(", ")}</dd>
          </div>
        ) : null}
      </dl>
    </section>
  );
}
