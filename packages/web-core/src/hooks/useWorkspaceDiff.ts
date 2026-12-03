"use client";

import { useEffect, useMemo, useState } from "react";

import { fetchWorkspaceGitDiff } from "../api";
import type { EventDiffPreview } from "../events";

export interface WorkspaceDiffOptions {
  host: string;
  token: string;
  sessionId: string;
  path: string | null;
  // The staged slice (index against HEAD), else the working tree against HEAD.
  staged: boolean;
  enabled: boolean;
  // The diff is read again when this changes.
  refreshKey: string | number;
}

export interface WorkspaceDiffState {
  data: EventDiffPreview | null;
  loading: boolean;
  error: string | null;
}

const IDLE: WorkspaceDiffState = { data: null, loading: false, error: null };
const LOADING: WorkspaceDiffState = { data: null, loading: true, error: null };

// One file's git diff, read while `enabled`. Another file, slice or refresh empties it at once, so
// the view shows loading and never another file's diff.
export function useWorkspaceDiff({ host, token, sessionId, path, staged, enabled, refreshKey }: WorkspaceDiffOptions): WorkspaceDiffState {
  const key = enabled && path ? `${host}|${sessionId}|${path}|${staged ? 1 : 0}|${refreshKey}` : null;
  const [loaded, setLoaded] = useState<{ key: string; data: EventDiffPreview | null; error: string | null } | null>(null);

  useEffect(() => {
    if (!key || !path) return;
    let cancelled = false;
    void fetchWorkspaceGitDiff(host, token, sessionId, path, staged)
      .then((data) => {
        if (!cancelled) setLoaded({ key, data, error: null });
      })
      .catch((e) => {
        if (!cancelled) setLoaded({ key, data: null, error: e instanceof Error ? e.message : "Failed to load diff" });
      });
    return () => {
      cancelled = true;
    };
    // The key carries every input that changes what is read.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, token]);

  const answered = key !== null && loaded?.key === key ? loaded : null;
  return useMemo(() => (key === null ? IDLE : answered ? { data: answered.data, loading: false, error: answered.error } : LOADING), [key, answered]);
}
