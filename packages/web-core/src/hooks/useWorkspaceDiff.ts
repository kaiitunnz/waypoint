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

interface LoadedDiff {
  key: string;
  data: EventDiffPreview | null;
  error: string | null;
}

// What the view shows for the read keyed `key`: nothing without a key, loading until that read has
// answered, then its answer. An answer to another key is never shown.
export function diffStateFor(key: string | null, loaded: LoadedDiff | null): WorkspaceDiffState {
  if (key === null) return IDLE;
  if (loaded?.key !== key) return LOADING;
  return { data: loaded.data, loading: false, error: loaded.error };
}

// One file's git diff, read while `enabled`. Another file, slice or refresh empties it at once, so
// the view shows loading and never another file's diff; turning it off forgets the answer.
export function useWorkspaceDiff({ host, token, sessionId, path, staged, enabled, refreshKey }: WorkspaceDiffOptions): WorkspaceDiffState {
  const key = enabled && path ? `${host}|${sessionId}|${path}|${staged ? 1 : 0}|${refreshKey}` : null;
  const [loaded, setLoaded] = useState<LoadedDiff | null>(null);

  useEffect(() => {
    if (!key || !path) {
      setLoaded(null);
      return;
    }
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

  return useMemo(() => diffStateFor(key, loaded), [key, loaded]);
}
