"use client";

import Link from "next/link";
import { useState } from "react";

import { humaniseBackend } from "@waypoint/web-core/backends";
import { rowKey, serverTime, type AskRowOf } from "@waypoint/web-core/merged";
import type { PendingAsk } from "@waypoint/web-core/types";

import { ServerScope } from "@/components/shell/ServerScope";
import { Badge } from "@/components/ui/Badge";
import { ActionChip } from "@/components/ui/ActionChip";
import { Icon } from "@/components/ui/Icon";
import { SectionHeading } from "@/components/ui/SectionHeading";
import { cx } from "@/lib/cx";
import { useShellData } from "@/lib/shell-data";

import { DecisionAsk } from "./DecisionAsk";
import { QuestionAsk } from "./QuestionAsk";
import styles from "./NeedsYouSection.module.css";

const PHONE_LIMIT = 3;

interface NeedsYouSectionProps {
  asks: AskRowOf[];
  // Open inbox items, which have no card here.
  inbox: number;
  // Board gates, which have no card here.
  board: number;
  phone: boolean;
  // Now on this client's clock.
  clock: number;
}

// One ask, read in its server's scope.
function Ask({ ask, now }: { ask: PendingAsk; now: number }) {
  const { catalog } = useShellData();
  const agent = humaniseBackend(ask.session_backend, catalog);
  return ask.kind === "question" ? <QuestionAsk ask={ask} agent={agent} now={now} /> : <DecisionAsk ask={ask} agent={agent} now={now} />;
}

function QueueLink({ count, place }: { count: number; place: string }) {
  if (count === 0) return null;
  return (
    <div className={styles.queueWrap}>
      <Link href="/inbox" className={styles.queueLink} aria-label={`${count} ${place}`}>
        <Badge count={count} />
        <span aria-hidden="true">{place}</span>
        <Icon name="chevron-right" size={16} strokeWidth={2} />
      </Link>
    </div>
  );
}

export function NeedsYouSection({ asks, inbox, board, phone, clock }: NeedsYouSectionProps) {
  const [all, setAll] = useState(false);
  if (asks.length === 0 && inbox === 0 && board === 0) return null;
  const folded = phone && !all && asks.length > PHONE_LIMIT;
  const shown = folded ? asks.slice(0, PHONE_LIMIT) : asks;

  return (
    <section className={cx(styles.section, !phone && styles.full)}>
      <SectionHeading title="Needs you" count={asks.length + inbox + board} dense={phone} />
      <div className={styles.cards}>
        {shown.map(({ server, ask }) => (
          <ServerScope key={rowKey(server.key, ask.id)} server={server.key} fallback={null}>
            <Ask ask={ask} now={serverTime(server, clock)} />
          </ServerScope>
        ))}
      </div>
      {folded ? (
        <div className={styles.more}>
          <ActionChip icon="chevron-down" onClick={() => setAll(true)}>
            Show {asks.length - PHONE_LIMIT} more
          </ActionChip>
        </div>
      ) : null}
      <QueueLink count={inbox} place="in inbox" />
      <QueueLink count={board} place="on board" />
    </section>
  );
}
