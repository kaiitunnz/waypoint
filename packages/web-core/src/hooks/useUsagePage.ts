"use client";

import { useCallback, useEffect, useState } from "react";

import { fetchUsageDashboard, refreshUsageDashboard } from "../api";
import type { UsageDashboardResponse } from "../types";
import { UsageRequests } from "../usageRequests";
import { useFocusRefresh } from "./useFocusRefresh";

export type UsagePageStatus = "loading" | "ready" | "unavailable";

export interface UsagePageState {
  status: UsagePageStatus;
  // The last answer; kept while a later poll fails.
  response: UsageDashboardResponse | null;
  refreshing: boolean;
  // The latest Refresh failed; cleared when the next one starts.
  refreshFailed: boolean;
  // Probes the sources (POST /api/usage/refresh); ignored while one runs.
  refresh: () => void;
  retry: () => void;
}

const POLL_MS = 60_000;
const FOCUS_THROTTLE_MS = 15_000;

// The whole /api/usage answer for the Usage page: read on mount, again when the window returns to view and
// every minute while it is visible.
export function useUsagePage(host: string, token: string): UsagePageState {
  const [response, setResponse] = useState<UsageDashboardResponse | null>(null);
  const [failed, setFailed] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshFailed, setRefreshFailed] = useState(false);
  const [requests] = useState(() => new UsageRequests());
  const status: UsagePageStatus = response ? "ready" : failed ? "unavailable" : "loading";

  const accept = useCallback((next: UsageDashboardResponse) => {
    setResponse(next);
    setFailed(false);
  }, []);

  const poll = useCallback(() => {
    if (!host || !token) return;
    const ticket = requests.startPoll();
    if (!ticket) return;
    fetchUsageDashboard(host, token)
      .then((next) => {
        if (requests.pollLands(ticket)) accept(next);
      })
      .catch(() => {
        if (requests.pollLands(ticket)) setFailed(true);
      })
      .finally(() => requests.endPoll(ticket));
  }, [host, token, accept, requests]);

  const refresh = useCallback(() => {
    if (!host || !token) return;
    const ticket = requests.startRefresh();
    if (!ticket) return;
    setRefreshing(true);
    setRefreshFailed(false);
    refreshUsageDashboard(host, token)
      .then((next) => {
        if (requests.refreshLands(ticket)) accept(next);
      })
      .catch(() => {
        if (!requests.refreshLands(ticket)) return;
        setRefreshFailed(true);
        setFailed(true);
      })
      .finally(() => {
        if (!requests.refreshLands(ticket)) return;
        requests.endRefresh(ticket);
        setRefreshing(false);
      });
  }, [host, token, accept, requests]);

  const retry = useCallback(() => {
    setFailed(false);
    poll();
  }, [poll]);

  useEffect(() => {
    if (!host || !token) return;
    poll();
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") poll();
    }, POLL_MS);
    return () => {
      clearInterval(timer);
      requests.reset();
      setResponse(null);
      setFailed(false);
      setRefreshing(false);
      setRefreshFailed(false);
    };
  }, [host, token, poll, requests]);

  useFocusRefresh(poll, Boolean(host && token), FOCUS_THROTTLE_MS);

  return { status, response, refreshing, refreshFailed, refresh, retry };
}
