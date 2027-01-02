"use client";

import Link from "next/link";
import { useId, useState } from "react";

import { sessionHref } from "@waypoint/web-core/shellNav";
import { sessionLamp, shortModelLabel } from "@waypoint/web-core/sessionPresentation";
import type { SessionRecord } from "@waypoint/web-core/types";
import { foldedSessions } from "@waypoint/web-core/usagePage";

import { RailItem } from "@/components/sessions/RailItem";
import { ActionChip } from "@/components/ui/ActionChip";
import { Icon } from "@/components/ui/Icon";
import { cx } from "@/lib/cx";
import { useSessionsData } from "@/lib/shell-data";
import { useShellData } from "@/lib/shell-data";

import { CardHeading } from "./CardHeading";
import styles from "./AccountSessions.module.css";

interface AccountSessionsProps {
  sessions: SessionRecord[];
  now: number;
  // The windows are in the same card, so this block sits beside or below them.
  afterWindows: boolean;
}

export function AccountSessions({ sessions, now, afterWindows }: AccountSessionsProps) {
  const { askSessionIds } = useSessionsData();
  const { serverRef } = useShellData();
  const [expanded, setExpanded] = useState(false);
  const listId = useId();
  const { shown, foldable } = foldedSessions(sessions, expanded);
  return (
    <div className={cx(styles.sessions, afterWindows && styles.after)}>
      <CardHeading>
        Sessions <span className={styles.count}>{sessions.length}</span>
      </CardHeading>
      <ul id={listId} className={styles.list}>
        {shown.map((session) => (
          <li key={session.id}>
            <RailItem
              session={session}
              lamp={sessionLamp(session, askSessionIds.has(session.id))}
              section="live"
              now={now}
              sub={null}
              className={styles.row}
              timeClassName={styles.time}
              render={({ className, children }) => (
                <Link href={sessionHref(session.id, serverRef)} className={className}>
                  {children}
                  <span className={styles.model}>{shortModelLabel(session)}</span>
                  <span className={styles.chevron}>
                    <Icon name="chevron-right" size={16} strokeWidth={2} />
                  </span>
                </Link>
              )}
            />
          </li>
        ))}
      </ul>
      {foldable ? (
        <ActionChip className={styles.more} aria-expanded={expanded} aria-controls={listId} onClick={() => setExpanded(!expanded)}>
          {expanded ? "Show less" : `Show all ${sessions.length}`}
        </ActionChip>
      ) : null}
    </div>
  );
}
