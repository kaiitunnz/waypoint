"use client";

import { useEffect, useRef, useState } from "react";

import { fetchWorkspaceGitStatus } from "../api";
import { summarizeChanges, type ChangesSummary } from "../session/changesSummary";

// The workspace's git status, reloaded when `refreshKey` changes (such as at the end of a
// turn) and when the window returns to view. Null while loading and where git status is
// unavailable (off, no repository); a failed refresh keeps the last result.
export function useWorkspaceGitStatus(host: string, token: string, sessionId: string, refreshKey: string): ChangesSummary | null {
  const [loaded, setLoaded] = useState<{ sessionId: string; summary: ChangesSummary | null } | null>(null);
  const [focusTick, setFocusTick] = useState(0);
  const lastFocus = useRef(0);

  useEffect(() => {
    // Becoming visible and gaining focus fire together; one reload serves both.
    const onVisible = () => {
      if (document.visibilityState !== "visible") return;
      const now = Date.now();
      if (now - lastFocus.current < 1000) return;
      lastFocus.current = now;
      setFocusTick((tick) => tick + 1);
    };
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("focus", onVisible);
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("focus", onVisible);
    };
  }, []);

  useEffect(() => {
    // Drops a response that arrives after a later request was issued.
    let current = true;
    fetchWorkspaceGitStatus(host, token, sessionId)
      .then((status) => {
        if (current) setLoaded({ sessionId, summary: summarizeChanges(status) });
      })
      .catch(() => {
        if (current) setLoaded((prev) => prev ?? { sessionId, summary: null });
      });
    return () => {
      current = false;
    };
  }, [host, token, sessionId, refreshKey, focusTick]);

  return loaded?.sessionId === sessionId ? loaded.summary : null;
}
