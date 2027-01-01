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

interface ShellBlockProps {
  command: string;
  // What stands at the right of the command line.
  status: ReactNode;
  className?: string;
  // Over the command line.
  from?: string | null;
  children?: ReactNode;
}

// The block of a command on the human's side.
export function ShellBlock({ command, status, className, from, children }: ShellBlockProps) {
  return (
    <div className={cx(styles.card, className)} role="group" aria-label="Command">
      {from ? <p className={styles.from}>From {from}</p> : null}
      <div className={styles.head}>
        <ShellPrompt className={styles.prompt} />
        <div className={styles.command}>
          <CommandText text={command} />
        </div>
        <span className={styles.status}>{status}</span>
      </div>
      {children}
    </div>
  );
}

interface ShellCardProps {
  view: UserShellView;
  ts: string;
}

// A command the human ran.
export function ShellCard({ view, ts }: ShellCardProps) {
  const status = statusOf(view);
  const stamped = (
    <>
      {status}
      <span className={styles.stamp}>
        {status ? (
          <span className={styles.dot} aria-hidden="true">
            ·
          </span>
        ) : null}
        <EventTime ts={ts} />
      </span>
    </>
  );
  return (
    <ShellBlock command={view.command} status={stamped} from={view.sender} className={view.state === "not_run" ? styles.refused : undefined}>
      {view.reason ? <p className={styles.reason}>{view.reason}</p> : null}
      {view.output ? (
        <div className={styles.body}>
          <FoldedText text={view.output} className={styles.out} />
        </div>
      ) : null}
    </ShellBlock>
  );
}
