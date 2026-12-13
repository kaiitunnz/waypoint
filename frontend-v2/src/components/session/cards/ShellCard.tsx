"use client";

import type { ReactNode } from "react";

import { formatCallDuration } from "@waypoint/web-core/session/toolRun";
import type { UserShellView } from "@waypoint/web-core/session/userShell";

import { cx } from "@/lib/cx";

import { CommandText, ShellPrompt } from "./CommandText";
import { EventTime } from "./EventTime";
import { FoldedText } from "./FoldedText";
import styles from "./ShellCard.module.css";

// What the command's state says, null where it has nothing to say.
function statusOf(view: UserShellView): ReactNode {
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
      return duration ? <span className={styles.quiet}>{duration.trim()}</span> : null;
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

// A command the human ran.
export function ShellCard({ view, ts }: ShellCardProps) {
  const status = statusOf(view);
  return (
    <div className={cx(styles.card, view.state === "not_run" && styles.refused)} role="group" aria-label="Command">
      {view.sender ? <p className={styles.from}>From {view.sender}</p> : null}
      <div className={styles.head}>
        <ShellPrompt className={styles.prompt} />
        <div className={styles.command}>
          <CommandText text={view.command} />
        </div>
        <span className={styles.status}>
          {status}
          <span className={styles.stamp}>
            {status ? (
              <span className={styles.dot} aria-hidden="true">
                ·
              </span>
            ) : null}
            <EventTime ts={ts} />
          </span>
        </span>
      </div>
      {view.reason ? <p className={styles.reason}>{view.reason}</p> : null}
      {view.output ? (
        <div className={styles.body}>
          <FoldedText text={view.output} className={styles.out} />
        </div>
      ) : null}
    </div>
  );
}
