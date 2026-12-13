"use client";

import { formatCallDuration } from "@waypoint/web-core/session/toolRun";
import type { UserShellView } from "@waypoint/web-core/session/userShell";

import { cx } from "@/lib/cx";

import { CommandText, ShellPrompt } from "./CommandText";
import { EventTime } from "./EventTime";
import { FoldedText } from "./FoldedText";
import styles from "./ShellCard.module.css";

function Status({ view }: { view: UserShellView }) {
  const { state, exitCode, durationMs } = view;
  const duration = durationMs !== null ? ` ${formatCallDuration(durationMs)}` : "";
  switch (state) {
    case "waiting":
      return <span className={styles.quiet}>Waiting</span>;
    case "running":
      return (
        <span className={styles.quiet} role="img" aria-label="Running">
          …
        </span>
      );
    case "done":
      return (
        <span className={styles.ok}>
          <span role="img" aria-label="Done">
            ✓
          </span>
          {duration}
        </span>
      );
    case "failed":
      return (
        <span className={styles.bad}>
          <span role="img" aria-label="Failed">
            ✕
          </span>
          {exitCode !== null ? ` exit ${exitCode}` : ""}
          {duration}
        </span>
      );
    case "finished":
      return <span className={styles.quiet}>{duration.trim()}</span>;
    case "sent":
      return <span className={styles.quiet}>Sent</span>;
    case "not_run":
      return <span className={styles.bad}>Not run</span>;
    case "ended":
      return <span className={styles.quiet}>Ended</span>;
  }
}

interface ShellCardProps {
  view: UserShellView;
  ts: string;
}

// A command the human ran: one sunken block on their side, the command line over its output.
export function ShellCard({ view, ts }: ShellCardProps) {
  return (
    <div className={styles.card} role="group" aria-label="Command">
      {view.sender ? <p className={styles.from}>From {view.sender}</p> : null}
      <div className={cx(styles.block, view.state === "not_run" && styles.refused)}>
        <div className={styles.head}>
          <ShellPrompt className={styles.prompt} />
          <div className={styles.command}>
            <CommandText text={view.command} />
          </div>
          <span className={styles.status}>
            <Status view={view} />
          </span>
        </div>
        {view.reason ? <p className={styles.reason}>{view.reason}</p> : null}
        {view.output ? (
          <div className={styles.body}>
            <FoldedText text={view.output} className={styles.out} />
          </div>
        ) : null}
      </div>
      <div className={styles.foot}>
        <EventTime ts={ts} />
      </div>
    </div>
  );
}
