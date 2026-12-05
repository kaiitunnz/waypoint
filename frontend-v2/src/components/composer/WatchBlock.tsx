"use client";

import { useServerNow } from "@waypoint/web-core/hooks/useServerNow";
import { watchDetail } from "@waypoint/web-core/session/contextWatch";
import type { ContextWatchSummary } from "@waypoint/web-core/types";
import { splitPath } from "@waypoint/web-core/workspacePaths";

import { PathLabel } from "@/components/session/cards/PathLabel";
import { Lead } from "@/components/session/watch/Lead";
import { WatchControls } from "@/components/session/watch/WatchControls";
import type { WatchControlsApi } from "@/components/session/watch/useWatchControls";
import { VisuallyHidden } from "@/components/ui/VisuallyHidden";
import { cx } from "@/lib/cx";

import styles from "./Usage.module.css";

interface WatchBlockProps {
  summary: ContextWatchSummary;
  sessionId: string | null;
  controls: WatchControlsApi;
}

export function WatchBlock({ summary, sessionId, controls }: WatchBlockProps) {
  const detail = watchDetail(summary, useServerNow(60_000));
  return (
    <section className={styles.block}>
      <header className={styles.head}>
        <h3>Context watch</h3>
        <WatchControls summary={summary} controls={controls} />
      </header>
      <p className={styles.line}>
        <span className={styles.watchState} data-tone={detail.state.tone}>
          {detail.line}
        </span>
        {detail.when ? (
          <>
            <VisuallyHidden>, </VisuallyHidden>
            <span className={styles.watchWhen}>{detail.when}</span>
          </>
        ) : null}
      </p>
      {detail.gloss ? <p className={styles.muted}>{detail.gloss}</p> : null}
      <dl className={cx(styles.meta, styles.watchMeta)}>
        <div>
          <dt>Lead</dt>
          <dd>
            <Lead summary={summary} sessionId={sessionId} />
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
            <dd>
              <PathLabel {...splitPath(detail.notes)} full={detail.notes} />
            </dd>
          </div>
        ) : null}
        {detail.prompts.length > 0 ? (
          <div className={styles.full}>
            <dt>Custom prompts</dt>
            <dd className="mono">{detail.prompts.join(", ")}</dd>
          </div>
        ) : null}
      </dl>
    </section>
  );
}
