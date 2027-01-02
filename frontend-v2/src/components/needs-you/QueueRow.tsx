"use client";

import { AskGone } from "@/components/sessions/AskGone";
import { AtServer } from "@/components/shell/AtServer";
import { useStaleWord } from "@/components/shell/useStaleWord";
import { StatusLamp } from "@/components/ui/StatusLamp";
import { cx } from "@/lib/cx";

import { AskRowActions } from "./AskRowActions";
import { CheckMark } from "./CheckMark";
import { QueueItemShell, type QueueItemProps } from "./QueueItemShell";
import styles from "./QueueRow.module.css";

export function QueueRow({ selected, ...props }: QueueItemProps & { selected: boolean }) {
  const { entry, view, time, selecting, checked } = props;
  const stale = useStaleWord();
  const lead = stale && entry.source === "sessions" ? <StatusLamp state="exited" size="sm" flat /> : view.lead;
  const actions =
    entry.source === "sessions" && !selecting ? (
      stale ? (
        <span className={styles.gone}>
          <AskGone sessionId={entry.ask.session_id} word={stale} />
        </span>
      ) : (
        <AskRowActions ask={entry.ask} />
      )
    ) : null;

  return (
    <QueueItemShell
      {...props}
      classes={{
        item: cx(styles.row, selected && styles.selected, view.quiet && styles.quiet, stale && styles.stale),
        target: cx(styles.main, view.strong && styles.strong, view.whole && styles.whole),
        slide: styles.slide,
        trash: styles.trash,
      }}
      link={{ replace: true, scroll: false, "aria-current": selected ? "true" : undefined }}
      footer={actions}
    >
      <span className={styles.lead}>
        {selecting && entry.source === "inbox" ? <CheckMark checked={checked} /> : lead}
      </span>
      <span className={styles.source}>
        <span className={styles.name}>{view.name}</span>
        <span className={styles.kind}>
          <AtServer text={view.kind} />
        </span>
      </span>
      <span className={styles.time}>{time}</span>
      <span className={styles.headline}>{view.headline}</span>
      {view.detail ? <span className={styles.detail}>{view.detail}</span> : null}
    </QueueItemShell>
  );
}
