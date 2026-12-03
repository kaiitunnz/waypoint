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
  // A read made for a new `refreshKey` leaves the file's last diff on screen until it answers, and an
  // answer that matches it changes nothing. Another file or slice still shows loading.
  keepOnRefresh?: boolean;
}

export interface WorkspaceDiffState {
  data: EventDiffPreview | null;
  loading: boolean;
  error: string | null;
}

const IDLE: WorkspaceDiffState = { data: null, loading: false, error: null };
const LOADING: WorkspaceDiffState = { data: null, loading: true, error: null };

interface LoadedDiff {
  // What the diff is of (file and slice), and the read it answers (that plus the refresh key).
  identity: string;
  key: string;
  data: EventDiffPreview | null;
  error: string | null;
}

// What the view shows for the read keyed `key` of the diff `identity`: nothing without a key, loading
// until that read has answered, then its answer. An answer to another file or slice is never shown;
// an answer to an earlier refresh of the same diff is, when `keepOnRefresh`.
export function diffStateFor(key: string | null, identity: string | null, loaded: LoadedDiff | null, keepOnRefresh = false): WorkspaceDiffState {
  if (key === null) return IDLE;
  const shown = loaded?.key === key || (keepOnRefresh && loaded?.identity === identity) ? loaded : null;
  if (!shown) return LOADING;
  return { data: shown.data, loading: false, error: shown.error };
}

// The answer to hand the view: the previous diff itself when the new read came back the same, so a
// refresh that changed nothing is not seen.
export function keepDiffIfUnchanged(previous: EventDiffPreview | null | undefined, next: EventDiffPreview | null): EventDiffPreview | null {
  return previous && next && JSON.stringify(previous) === JSON.stringify(next) ? previous : next;
}

// One file's git diff, read while `enabled`. Another file or slice empties it at once, so the view
// shows loading and never another file's diff; so does a refresh, unless `keepOnRefresh`. Turning it
// off forgets the answer.
export function useWorkspaceDiff({ host, token, sessionId, path, staged, enabled, refreshKey, keepOnRefresh = false }: WorkspaceDiffOptions): WorkspaceDiffState {
  const identity = enabled && path ? `${host}|${sessionId}|${path}|${staged ? 1 : 0}` : null;
  const key = identity && `${identity}|${refreshKey}`;
  const [loaded, setLoaded] = useState<LoadedDiff | null>(null);

  useEffect(() => {
    if (!key || !identity || !path) {
      setLoaded(null);
      return;
    }
    let cancelled = false;
    void fetchWorkspaceGitDiff(host, token, sessionId, path, staged)
      .then((data) => {
        if (!cancelled) {
          setLoaded((previous) => ({ identity, key, data: previous?.identity === identity ? keepDiffIfUnchanged(previous.data, data) : data, error: null }));
        }
      })
      .catch((e) => {
        if (!cancelled) setLoaded({ identity, key, data: null, error: e instanceof Error ? e.message : "Failed to load diff" });
      });
    return () => {
      cancelled = true;
    };
    // The key carries every input that changes what is read.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, token]);

  return useMemo(() => diffStateFor(key, identity, loaded, keepOnRefresh), [key, identity, loaded, keepOnRefresh]);
}
