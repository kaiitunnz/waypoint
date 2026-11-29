"use client";

import { useEffect, useRef, useState } from "react";

import { fetchWorkspaceGitStatus } from "../api";
import { summarizeChanges, type ChangesSummary } from "../session/changesSummary";

// The session workspace's changes, read from git status. `refreshKey` reloads them
// when it changes, such as at the end of a turn; so does the window coming back into
// view. Null while loading and wherever git status is unavailable (off, no
// repository); a failed refresh keeps what the session last showed.
export function useWorkspaceGitStatus(host: string, token: string, sessionId: string, refreshKey: string): ChangesSummary | null {
  const [loaded, setLoaded] = useState<{ sessionId: string; summary: ChangesSummary | null } | null>(null);
  const [focusTick, setFocusTick] = useState(0);
  const lastFocus = useRef(0);

  useEffect(() => {
    // Becoming visible and gaining focus arrive together.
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
    // A later request supersedes this one even where it answers first.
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
