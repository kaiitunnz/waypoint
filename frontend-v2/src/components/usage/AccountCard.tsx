import type { SessionRecord } from "@waypoint/web-core/types";
import type { AccountView } from "@waypoint/web-core/usagePage";

import { cx } from "@/lib/cx";

import { AccountSessions } from "./AccountSessions";
import styles from "./AccountCard.module.css";
import { ProviderDetails } from "./ProviderDetails";
import { ProviderProblem } from "./ProviderProblem";
import { WindowRows } from "./WindowRows";

interface AccountCardProps {
  account: AccountView;
  sessions: SessionRecord[];
  askSessionIds: ReadonlySet<string>;
  now: number;
}

// One account: its limits, the sessions drawing on it, a provider's 7 days and any provider problem.
export function AccountCard({ account, sessions, askSessionIds, now }: AccountCardProps) {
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
            <AccountSessions sessions={sessions} askSessionIds={askSessionIds} now={now} afterWindows={hasWindows} />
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
