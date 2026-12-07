"use client";

import { accountSessions, type AccountView } from "@waypoint/web-core/usagePage";

import { cx } from "@/lib/cx";
import { useSessionsData } from "@/lib/shell-data";

import { AccountSessions } from "./AccountSessions";
import styles from "./AccountCard.module.css";
import { ProviderDetails } from "./ProviderDetails";
import { ProviderProblem } from "./ProviderProblem";
import { WindowRows } from "./WindowRows";

export function AccountCard({ account, now }: { account: AccountView; now: number }) {
  const { visible } = useSessionsData();
  const sessions = accountSessions(account, visible);
  const hasWindows = account.windows.length > 0;
  const hasSessions = sessions.length > 0;
  // A card with nothing but a problem shows it under the name; any other shows it last.
  const problemFirst = account.problem !== null && !hasWindows && !account.details;
  return (
    <article className={styles.account} aria-label={account.name}>
      <header className={cx(styles.head, account.source === null && styles.bare)}>
        <h3 className={styles.name}>{account.name}</h3>
        {account.source ? <span className={styles.source}>{account.source}</span> : null}
        {account.updated.text ? (
          <span className={cx(styles.updated, account.updated.warn && styles.warn)}>{account.updated.text}</span>
        ) : null}
      </header>
      {account.problem && problemFirst ? <ProviderProblem problem={account.problem} bare /> : null}
      {hasWindows || hasSessions ? (
        <div className={cx(styles.body, hasWindows && hasSessions && styles.beside)}>
          {hasWindows ? <WindowRows account={account.name} windows={account.windows} /> : null}
          {hasSessions ? (
            <AccountSessions sessions={sessions} now={now} afterWindows={hasWindows} />
          ) : null}
        </div>
      ) : account.sessionRef !== null ? (
        <p className={styles.none}>No limits reported</p>
      ) : null}
      {account.details ? <ProviderDetails details={account.details} /> : null}
      {account.problem && !problemFirst ? <ProviderProblem problem={account.problem} bare={false} /> : null}
    </article>
  );
}
