"use client";

import { useCallback, useEffect, useState } from "react";

import { fetchUsageDashboard, refreshUsageDashboard } from "../api";
import type { UsageDashboardBucket, UsageDashboardResponse } from "../types";

export interface UsageSummaryState {
  // Null until the first fetch lands, and again when usage is unavailable.
  buckets: UsageDashboardBucket[] | null;
  refreshing: boolean;
  refresh: () => void;
}

// One rate-limit snapshot per account from /api/usage, fetched once; no polling.
export function useUsageSummary(host: string, token: string): UsageSummaryState {
  const [response, setResponse] = useState<UsageDashboardResponse | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  useEffect(() => {
    if (!host || !token) return;
    let active = true;
    fetchUsageDashboard(host, token)
      .then((next) => {
        if (active) setResponse(next);
      })
      .catch(() => {
        if (active) setResponse(null);
      });
    return () => {
      active = false;
      setResponse(null);
    };
  }, [host, token]);

  const refresh = useCallback(() => {
    if (!host || !token) return;
    setRefreshing(true);
    refreshUsageDashboard(host, token)
      .then(setResponse)
      // The buckets already shown stay.
      .catch(() => undefined)
      .finally(() => setRefreshing(false));
  }, [host, token]);

  return {
    buckets: response?.buckets ?? null,
    refreshing,
    refresh,
  };
}
