"use client";

import { useMemo, type ReactElement, type ReactNode } from "react";

import { highlightRuns } from "@waypoint/web-core/fuzzy";
import { useConversationPreviews } from "@waypoint/web-core/hooks/useConversationPreviews";
import type { SessionRow } from "@waypoint/web-core/merged";
import { askTitle } from "@waypoint/web-core/pendingAskActions";
import {
  brightPreview,
  formatSessionTime,
  lampWord,
  sessionLamp,
  showsUnread,
  spokenStatus,
  type SessionLamp,
} from "@waypoint/web-core/sessionPresentation";
import type { SwitcherSection } from "@waypoint/web-core/switcher";
import type { SessionRecord } from "@waypoint/web-core/types";

import { AtServer } from "@/components/shell/AtServer";
import { useShowsServer } from "@/components/shell/ShowsServer";
import { useStaleWord } from "@/components/shell/useStaleWord";
import { StatusLamp } from "@/components/ui/StatusLamp";
import { TitleText } from "@/components/ui/SummaryText";
import { cx } from "@/lib/cx";
import type { ListedServer } from "@/lib/listed-servers";

import { ActivityLine } from "./ActivityLine";
import styles from "./RailItem.module.css";
import { SessionTime } from "./SessionTime";
import { useMergedActivities } from "./useMergedActivities";

// Each row's lamp and second line, which is null on a one-line row. The previews load
// for `previewed`, each from its own server.
export function useRailRows(servers: readonly ListedServer[], previewed: readonly SessionRow[]) {
  const [previews] = useConversationPreviews();
  const activities = useMergedActivities(servers, previewed, previews);
  const byKey = useMemo(() => new Map(servers.map((server) => [server.saved.key, server.data?.sessions])), [servers]);
  const railRow = (row: SessionRow, section: SwitcherSection): { lamp: SessionLamp; sub: ReactNode } => {
    const { session, server } = row;
    const feed = byKey.get(server.key);
    const lamp = sessionLamp(session, feed?.askSessionIds.has(session.id) ?? false);
    if (section === "exited" || (!previews && section !== "needs")) return { lamp, sub: null };
    // A Needs-you row keeps its ask line.
    const ask = section === "needs" ? feed?.pendingAsks?.items.find((item) => item.session_id === session.id) : undefined;
    const sub = ask ? (
      <TitleText title={askTitle(ask, session.cwd)} />
    ) : (
      <ActivityLine
        fallback={lampWord(lamp, session.status)}
        activity={activities.activityOf(row)}
        bright={brightPreview(session, lamp)}
      />
    );
    return { lamp, sub };
  };
  // `readers` are rendered by the list, and read each server.
  return { readers: activities.readers, railRow };
}

interface RailHeadingProps {
  as: "h3" | "div";
  label: string;
  count: number;
  // The list's padding for the heading.
  className: string;
}

export function RailHeading({ as: Heading, label, count, className }: RailHeadingProps) {
  return (
    <Heading className={cx(styles.sectionHead, className)}>
      {label} <span className={styles.count}>{count}</span>
    </Heading>
  );
}

interface RailItemProps {
  session: SessionRecord;
  lamp: SessionLamp;
  section: SwitcherSection;
  now: number;
  // Characters of the title that match a search.
  positions?: number[];
  sub: ReactNode;
  // The row's place and fill in its list.
  className: string;
  timeClassName?: string;
  // Draws the row's element, a link or an option, with these.
  render: (row: { className: string; children: ReactNode }) => ReactElement;
}

// A session row.
export function RailItem({
  session,
  lamp,
  section,
  now,
  positions = [],
  sub,
  className,
  timeClassName,
  render,
}: RailItemProps) {
  const showsServer = useShowsServer();
  const stale = useStaleWord();
  const unread = !stale && showsUnread(session);
  const line = showsServer ? <AtServer text={sub} /> : sub;
  return render({
    className: cx(
      styles.item,
      line === null && styles.single,
      unread && styles.unread,
      lamp === "exited" && styles.exited,
      stale && styles.stale,
      className,
    ),
    children: (
      <>
        <StatusLamp state={stale ? "exited" : lamp} size="sm" label={stale ?? spokenStatus(lampWord(lamp, session.status), unread)} />
        <span className={styles.name}>
          {highlightRuns(session.title, positions).map((run, index) =>
            run.hit ? (
              <b key={index} className={styles.hit}>
                {run.value}
              </b>
            ) : (
              run.value
            ),
          )}
        </span>
        <span className={cx(styles.time, timeClassName)}>
          <SessionTime
            time={formatSessionTime(session.last_event_at, now)}
            // Under a heading that does not say it is pinned.
            pinned={section !== "pinned" && Boolean(session.pinned_at)}
            unread={unread}
          />
        </span>
        {line === null ? null : <span className={styles.sub}>{line}</span>}
      </>
    ),
  });
}
