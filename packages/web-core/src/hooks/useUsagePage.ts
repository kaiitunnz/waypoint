"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { fetchUsageDashboard, isAuthError, refreshUsageDashboard } from "../api";
import type { UsageDashboardResponse } from "../types";
import { acceptsPoll } from "../usagePage";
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
  // Refs, not state: the answers arrive later than the render that asked.
  const generation = useRef(0);
  const refreshEpoch = useRef(0);
  const refreshingRef = useRef(false);
  const polling = useRef(false);
  const answered = useRef(false);

  const accept = useCallback((next: UsageDashboardResponse) => {
    answered.current = true;
    setResponse(next);
    setStatus("ready");
  }, []);

  const poll = useCallback(() => {
    if (!host || !token || refreshingRef.current || polling.current) return;
    polling.current = true;
    const mine = generation.current;
    const epoch = refreshEpoch.current;
    fetchUsageDashboard(host, token)
      .then((next) => {
        if (mine === generation.current && acceptsPoll(epoch, refreshEpoch.current, refreshingRef.current)) {
          accept(next);
        }
      })
      .catch((error) => {
        if (mine !== generation.current) return;
        if (isAuthError(error)) onAuthFailure?.();
        if (!answered.current) setStatus("unavailable");
      })
      .finally(() => {
        if (mine === generation.current) polling.current = false;
      });
  }, [host, token, onAuthFailure, accept]);

  const refresh = useCallback(() => {
    if (!host || !token || refreshingRef.current) return;
    refreshingRef.current = true;
    refreshEpoch.current += 1;
    setRefreshing(true);
    setRefreshFailed(false);
    const mine = generation.current;
    refreshUsageDashboard(host, token)
      .then((next) => {
        if (mine === generation.current) accept(next);
      })
      .catch((error) => {
        if (mine !== generation.current) return;
        if (isAuthError(error)) onAuthFailure?.();
        setRefreshFailed(true);
        if (!answered.current) setStatus("unavailable");
      })
      .finally(() => {
        if (mine !== generation.current) return;
        refreshingRef.current = false;
        setRefreshing(false);
      });
  }, [host, token, onAuthFailure, accept]);

  const retry = useCallback(() => {
    setStatus("loading");
    poll();
  }, [poll]);

  useEffect(() => {
    if (!host || !token) return;
    polling.current = false;
    refreshingRef.current = false;
    answered.current = false;
    poll();
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") poll();
    }, POLL_MS);
    return () => {
      clearInterval(timer);
      generation.current += 1;
      setResponse(null);
      setStatus("loading");
      setRefreshing(false);
      setRefreshFailed(false);
    };
  }, [host, token, poll]);

  useFocusRefresh(poll, Boolean(host && token), FOCUS_THROTTLE_MS);

  return { status, response, refreshing, refreshFailed, refresh, retry };
}
