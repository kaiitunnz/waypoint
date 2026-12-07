"use client";

import type { SessionRecord } from "@waypoint/web-core/types";
import type { UsagePageState } from "@waypoint/web-core/hooks/useUsagePage";
import { accountSessions, type AccountView } from "@waypoint/web-core/usagePage";

import { ActionChip } from "@/components/ui/ActionChip";
import { EmptyState } from "@/components/ui/EmptyState";
import { SectionHeading } from "@/components/ui/SectionHeading";
import { cx } from "@/lib/cx";

import { AccountCard } from "./AccountCard";
import styles from "./AccountsSection.module.css";

interface AccountsSectionProps {
  usage: UsagePageState;
  accounts: AccountView[];
  // The sessions the home lists.
  sessions: SessionRecord[];
  askSessionIds: ReadonlySet<string>;
  now: number;
}

export function AccountsSection({ usage, accounts, sessions, askSessionIds, now }: AccountsSectionProps) {
  const { status, refreshing } = usage;
  const idle = !refreshing && status !== "loading";
  if (status === "unavailable") {
    return (
      <section>
        <SectionHeading title="Accounts" />
        <div className={styles.state}>
          <EmptyState
            title="Usage unavailable"
            detail="The usage request failed."
            action={
              <ActionChip icon="refresh" onClick={usage.retry}>
                Retry
              </ActionChip>
            }
          />
        </div>
      </section>
    );
  }
  return (
    <section aria-busy={status === "loading"}>
      <SectionHeading
        title="Accounts"
        count={accounts.length > 0 ? accounts.length : undefined}
        action={
          <span className={styles.action}>
            <ActionChip
              icon="refresh"
              className={cx(refreshing && styles.busy)}
              aria-disabled={!idle}
              aria-busy={refreshing}
              onClick={idle ? usage.refresh : undefined}
            >
              {refreshing ? "Refreshing" : "Refresh"}
            </ActionChip>
          </span>
        }
      />
      {status === "ready" && accounts.length === 0 ? (
        <div className={styles.state}>
          <EmptyState title="No accounts" detail="No account has reported usage yet." />
        </div>
      ) : (
        <div className={styles.list}>
          {accounts.map((account) => (
            <AccountCard
              key={account.key}
              account={account}
              sessions={accountSessions(account, sessions)}
              askSessionIds={askSessionIds}
              now={now}
            />
          ))}
        </div>
      )}
    </section>
  );
}
