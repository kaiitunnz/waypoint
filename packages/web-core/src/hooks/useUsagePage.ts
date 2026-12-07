"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { fetchUsageDashboard, isAuthError, refreshUsageDashboard } from "../api";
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
// every minute while it is visible. `onAuthFailure` must be stable.
export function useUsagePage(host: string, token: string, onAuthFailure?: () => void): UsagePageState {
  const [response, setResponse] = useState<UsageDashboardResponse | null>(null);
  const [status, setStatus] = useState<UsagePageStatus>("loading");
  const [refreshing, setRefreshing] = useState(false);
  const [refreshFailed, setRefreshFailed] = useState(false);
  const [requests] = useState(() => new UsageRequests());
  const answered = useRef(false);

  const accept = useCallback((next: UsageDashboardResponse) => {
    answered.current = true;
    setResponse(next);
    setStatus("ready");
  }, []);

  const poll = useCallback(() => {
    if (!host || !token) return;
    const ticket = requests.startPoll();
    if (!ticket) return;
    fetchUsageDashboard(host, token)
      .then((next) => {
        if (requests.pollLands(ticket)) accept(next);
      })
      .catch((error) => {
        if (!requests.pollLands(ticket)) return;
        if (isAuthError(error)) onAuthFailure?.();
        if (!answered.current) setStatus("unavailable");
      })
      .finally(() => requests.endPoll(ticket));
  }, [host, token, onAuthFailure, accept, requests]);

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
      .catch((error) => {
        if (!requests.refreshLands(ticket)) return;
        if (isAuthError(error)) onAuthFailure?.();
        setRefreshFailed(true);
        if (!answered.current) setStatus("unavailable");
      })
      .finally(() => {
        if (!requests.refreshLands(ticket)) return;
        requests.endRefresh(ticket);
        setRefreshing(false);
      });
  }, [host, token, onAuthFailure, accept, requests]);

  const retry = useCallback(() => {
    setStatus("loading");
    poll();
  }, [poll]);

  useEffect(() => {
    if (!host || !token) return;
    requests.reset();
    answered.current = false;
    poll();
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") poll();
    }, POLL_MS);
    return () => {
      clearInterval(timer);
      requests.reset();
      setResponse(null);
      setStatus("loading");
      setRefreshing(false);
      setRefreshFailed(false);
    };
  }, [host, token, poll, requests]);

  useFocusRefresh(poll, Boolean(host && token), FOCUS_THROTTLE_MS);

  return { status, response, refreshing, refreshFailed, refresh, retry };
}
