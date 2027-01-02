import type { ReactNode } from "react";

import { askTitle } from "@waypoint/web-core/pendingAskActions";
import { plainTitle } from "@waypoint/web-core/session/summary";
import { formatSessionTime } from "@waypoint/web-core/sessionPresentation";
import { sessionHref } from "@waypoint/web-core/shellNav";
import type { PendingAsk } from "@waypoint/web-core/types";

import { AtServer } from "@/components/shell/AtServer";
import { useStaleWord } from "@/components/shell/useStaleWord";
import { StatusLamp } from "@/components/ui/StatusLamp";
import { useShellData } from "@/lib/shell-data";

import { SourceLine } from "./SourceLine";
import styles from "./AskCard.module.css";
import { useAskSessions } from "./useAskSessions";

interface AskCardProps {
  ask: PendingAsk;
  agent: string;
  now: number;
  // False when the headline opens the ask: a card has one target at its top.
  linked: boolean;
  children: ReactNode;
}

export function AskCard({ ask, agent, now, linked, children }: AskCardProps) {
  const { serverRef } = useShellData();
  const stale = useStaleWord();
  const title = askTitle(ask, useAskSessions()(ask.session_id).cwd);
  return (
    <section className={styles.card} aria-label={`${ask.session_title}: ${plainTitle(title)}`}>
      <SourceLine
        className={stale ? styles.old : undefined}
        // A stale card holds no room for a lamp, so its title starts where its text does.
        lead={stale ? undefined : <StatusLamp state="needs" size="sm" flat />}
        name={ask.session_title}
        href={linked ? sessionHref(ask.session_id, serverRef) : undefined}
        kind={<AtServer text={agent} />}
        time={<time dateTime={ask.created_at}>{formatSessionTime(ask.created_at, now)}</time>}
      />
      {children}
    </section>
  );
}
