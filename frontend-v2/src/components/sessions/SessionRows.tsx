import Link from "next/link";
import type { ReactNode } from "react";

import type { SessionActivity } from "@waypoint/web-core/activity";
import {
  brightPreview,
  formatSessionTime,
  showsUnread,
  spokenStatus,
  type SessionLamp,
} from "@waypoint/web-core/sessionPresentation";
import { sessionHref } from "@waypoint/web-core/shellNav";
import type { SessionRecord } from "@waypoint/web-core/types";

import { AtServer } from "@/components/shell/AtServer";
import { useShowsServer } from "@/components/shell/ShowsServer";
import { useStaleWord } from "@/components/shell/useStaleWord";
import { ListRow } from "@/components/ui/List";
import { StatusLamp } from "@/components/ui/StatusLamp";

import { ActivityLine } from "./ActivityLine";
import { SessionTime } from "./SessionTime";
import styles from "./SessionRows.module.css";
import { cx } from "@/lib/cx";
import { useShellData } from "@/lib/shell-data";

interface RowProps {
  session: SessionRecord;
  lamp: SessionLamp;
  // The lamp's spoken name.
  word: string;
  now: number;
  agent: string;
  menu: ReactNode;
}

interface LiveTileProps extends RowProps {
  previews: boolean;
  activity: SessionActivity | null | undefined;
}

const time = (session: SessionRecord, now: number) => formatSessionTime(session.last_event_at, now);

// A result or exited row's time, marking a pin no heading names.
function RowTime({ session, now, unread }: { session: SessionRecord; now: number; unread?: boolean }) {
  return <SessionTime time={time(session, now)} pinned={Boolean(session.pinned_at)} unread={unread} />;
}

export function CompactRow({
  session,
  lamp,
  word,
  now,
  agent,
  menu,
  detailed,
}: RowProps & { detailed: boolean }) {
  const { serverRef } = useShellData();
  const showsServer = useShowsServer();
  const stale = useStaleWord();
  const when = <RowTime session={session} now={now} />;
  return (
    <ListRow
      href={sessionHref(session.id, serverRef)}
      lamp={stale ? "exited" : lamp}
      lampLabel={stale ?? word}
      title={session.title}
      compact
      dimmed
      trailing={
        showsServer ? (
          <span className={styles.trail}>
            <span className={styles.where}>
              <AtServer text={detailed ? <span className={styles.agent}>{agent}</span> : null} />
            </span>
            <span className={styles.when}>{when}</span>
          </span>
        ) : detailed ? (
          <span className={styles.trail}>
            <span className={styles.agent}>{agent}</span>
            <span className={styles.when}>{when}</span>
          </span>
        ) : (
          when
        )
      }
      actions={menu}
    />
  );
}

export function LiveTile({
  session,
  lamp,
  word,
  now,
  agent,
  menu,
  previews,
  activity,
}: LiveTileProps) {
  const { serverRef } = useShellData();
  const stale = useStaleWord();
  const unread = !stale && showsUnread(session);
  return (
    <li className={cx(styles.tileItem, stale && styles.stale)}>
      <Link href={sessionHref(session.id, serverRef)} className={cx(styles.tile, unread && styles.unread)}>
        <span className={styles.head}>
          <span className={styles.name}>{session.title}</span>
          <span className={styles.time}>
            <SessionTime time={time(session, now)} unread={unread} />
          </span>
        </span>
        <span className={styles.state}>
          {stale ? null : <StatusLamp state={lamp} size="sm" label={spokenStatus(word, unread)} />}
          <span>{stale ?? word}</span>
          <span className={styles.sep} aria-hidden="true">
            ·
          </span>
          <span className={styles.stateAgent}>
            <AtServer text={agent} />
          </span>
        </span>
        {previews ? (
          // The line above says the state, so an empty preview stays empty.
          <span className={styles.preview}>
            <ActivityLine fallback="" activity={activity} bright={brightPreview(session, lamp)} progressStyle="long" />
          </span>
        ) : null}
      </Link>
      <span className={styles.menu}>{menu}</span>
    </li>
  );
}

export function ResultRow({ session, lamp, word, now, agent, menu }: RowProps) {
  const { serverRef } = useShellData();
  const where = [agent, session.repo_name, session.branch].filter(Boolean).join(", ");
  const stale = useStaleWord();
  const unread = !stale && showsUnread(session);
  return (
    <ListRow
      href={sessionHref(session.id, serverRef)}
      lamp={stale ? "exited" : lamp}
      lampLabel={stale ?? spokenStatus(word, unread)}
      title={session.title}
      unread={unread}
      dimmed={Boolean(stale) || lamp === "exited"}
      status={<AtServer text={where} />}
      trailing={<RowTime session={session} now={now} unread={unread} />}
      actions={menu}
    />
  );
}
