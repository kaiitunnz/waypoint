"use client";

import { effortLabel } from "@waypoint/web-core/modelDisplay";
import type { SessionStanding } from "@waypoint/web-core/sessionPresentation";

import { Sheet } from "@/components/ui/Dialog";

import { SessionStatusLine } from "../SessionStatusLine";
import { Inspector, type InspectorProps } from "./Inspector";
import styles from "./SessionSheet.module.css";

interface SessionSheetProps extends Omit<InspectorProps, "surface"> {
  open: boolean;
  onClose: () => void;
  standing: SessionStanding;
  // "Claude Code, Opus 5.5".
  agent: string;
  // Shown in place of the session's title.
  title?: string;
}

// The session menu on touch.
export function SessionSheet({ open, onClose, standing, agent, title, ...inspector }: SessionSheetProps) {
  const { session } = inspector;
  const identity = (
    <div className={styles.identity}>
      <h2 className={styles.title}>{title ?? (session.title || "Session")}</h2>
      <SessionStatusLine standing={standing} agent={session.effort ? `${agent}, ${effortLabel(session.effort)}` : agent} className={styles.status} />
    </div>
  );
  return (
    <Sheet open={open} onClose={onClose} title="Session details" header={identity} closeAlign="start" flush>
      <Inspector surface="sheet" {...inspector} />
    </Sheet>
  );
}
