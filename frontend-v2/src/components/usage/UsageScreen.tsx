"use client";

import { useEffect, useMemo } from "react";

import { useServerNow } from "@waypoint/web-core/hooks/useServerNow";
import { useUsagePage } from "@waypoint/web-core/hooks/useUsagePage";
import { buildAccounts } from "@waypoint/web-core/usagePage";

import { PageHeader } from "@/components/ui/PageHeader";
import { useToast } from "@/components/ui/Toast";
import { handleAuthFailure } from "@/lib/auth";
import { useSessionsData, useShellData } from "@/lib/shell-data";

import { AccountsSection } from "./AccountsSection";
import styles from "./UsageScreen.module.css";

export function UsageScreen() {
  const { host, token, catalog } = useShellData();
  const { visible, askSessionIds } = useSessionsData();
  const now = useServerNow(30_000);
  const usage = useUsagePage(host, token, handleAuthFailure);
  const { toast, dismiss } = useToast();
  const { response, refreshFailed } = usage;
  const accounts = useMemo(() => (response ? buildAccounts(response, catalog, now) : []), [response, catalog, now]);

  useEffect(() => {
    if (!refreshFailed) return;
    toast({ message: "Could not refresh usage", tone: "error", key: "usage-refresh" });
    return () => dismiss("usage-refresh");
  }, [refreshFailed, toast, dismiss]);

  return (
    <>
      <PageHeader title="Usage" />
      <div className={styles.page}>
        <div className={styles.sections}>
          <AccountsSection usage={usage} accounts={accounts} sessions={visible} askSessionIds={askSessionIds} now={now} />
        </div>
      </div>
    </>
  );
}
