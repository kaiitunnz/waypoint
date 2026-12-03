"use client";

import { useEffect, useState } from "react";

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

// One file's git diff, read while `enabled`. A reload empties it first, so the view shows loading.
export function useWorkspaceDiff({ host, token, sessionId, path, staged, enabled, refreshKey }: WorkspaceDiffOptions): WorkspaceDiffState {
  const [state, setState] = useState<WorkspaceDiffState>({ data: null, loading: false, error: null });

  useEffect(() => {
    if (!enabled || !path) return;
    let cancelled = false;
    setState({ data: null, loading: true, error: null });
    void fetchWorkspaceGitDiff(host, token, sessionId, path, staged)
      .then((data) => {
        if (!cancelled) setState({ data, loading: false, error: null });
      })
      .catch((e) => {
        if (!cancelled) setState({ data: null, loading: false, error: e instanceof Error ? e.message : "Failed to load diff" });
      });
    return () => {
      cancelled = true;
    };
  }, [host, token, sessionId, path, staged, enabled, refreshKey]);

  return state;
}
