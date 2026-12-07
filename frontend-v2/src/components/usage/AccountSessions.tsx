"use client";

import Link from "next/link";
import { useId, useState } from "react";

import { sessionHref } from "@waypoint/web-core/shellNav";
import {
  formatSessionTime,
  lampWord,
  sessionLamp,
  shortModelLabel,
  showsUnread,
  spokenStatus,
} from "@waypoint/web-core/sessionPresentation";
import type { SessionRecord } from "@waypoint/web-core/types";
import { foldedSessions } from "@waypoint/web-core/usagePage";

import { SessionTime } from "@/components/sessions/SessionTime";
import { ActionChip } from "@/components/ui/ActionChip";
import { Icon } from "@/components/ui/Icon";
import { StatusLamp } from "@/components/ui/StatusLamp";
import { cx } from "@/lib/cx";

import styles from "./AccountSessions.module.css";

interface AccountSessionsProps {
  sessions: SessionRecord[];
  askSessionIds: ReadonlySet<string>;
  now: number;
  // The windows are in the same card, so this block sits beside or below them.
  afterWindows: boolean;
}

// The sessions drawing on an account that have not exited, each a link to its session.
export function AccountSessions({ sessions, askSessionIds, now, afterWindows }: AccountSessionsProps) {
  const [expanded, setExpanded] = useState(false);
  const listId = useId();
  const { shown, foldable } = foldedSessions(sessions, expanded);
  return (
    <div className={cx(styles.sessions, afterWindows && styles.after)}>
      <h4 className={styles.heading}>
        Sessions <span className={styles.count}>{sessions.length}</span>
      </h4>
      <ul id={listId} className={styles.list}>
        {shown.map((session) => {
          const lamp = sessionLamp(session, askSessionIds.has(session.id));
          const unread = showsUnread(session);
          const model = shortModelLabel(session);
          return (
            <li key={session.id}>
              <Link href={sessionHref(session.id)} className={cx(styles.row, unread && styles.unread)}>
                <StatusLamp state={lamp} size="sm" label={spokenStatus(lampWord(lamp, session.status), unread)} />
                <span className={styles.name}>{session.title}</span>
                {model ? <span className={styles.model}>{model}</span> : <span />}
                <span className={styles.time}>
                  <SessionTime time={formatSessionTime(session.last_event_at, now)} unread={unread} />
                </span>
                <span className={styles.chevron}>
                  <Icon name="chevron-right" size={16} strokeWidth={2} />
                </span>
              </Link>
            </li>
          );
        })}
      </ul>
      {foldable ? (
        <ActionChip className={styles.more} aria-expanded={expanded} aria-controls={listId} onClick={() => setExpanded(!expanded)}>
          {expanded ? "Show less" : `Show all ${sessions.length}`}
        </ActionChip>
      ) : null}
    </div>
  );
}
