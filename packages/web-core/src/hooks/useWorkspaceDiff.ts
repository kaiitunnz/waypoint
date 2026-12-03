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
  // Nothing is read while this is off, and what is shown stays; the diff is read again once it is on.
  active?: boolean;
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

// What a diff is of: another host, session, file or slice is another diff.
export function diffIdentity(host: string, sessionId: string, path: string, staged: boolean): string {
  return `${host}|${sessionId}|${path}|${staged ? 1 : 0}`;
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

// What is held once the read keyed `key` answers. With `keepOnRefresh`, a re-read of the diff already
// shown keeps it when it comes back the same, and keeps it, without an error, when it fails.
export function settleDiff(
  previous: LoadedDiff | null,
  identity: string,
  key: string,
  outcome: { data: EventDiffPreview | null } | { error: string },
  keepOnRefresh: boolean,
): LoadedDiff {
  const shown = keepOnRefresh && previous?.identity === identity ? previous.data : null;
  if ("error" in outcome) return shown ? { identity, key, data: shown, error: null } : { identity, key, data: null, error: outcome.error };
  return { identity, key, data: keepDiffIfUnchanged(shown, outcome.data), error: null };
}

// One file's git diff, read while `enabled` and `active`. Another file or slice empties it at once, so the view
// shows loading and never another file's diff; so does a refresh, unless `keepOnRefresh`. Turning
// `enabled` off forgets the answer; turning `active` off keeps it.
export function useWorkspaceDiff({ host, token, sessionId, path, staged, enabled, active = true, refreshKey, keepOnRefresh = false }: WorkspaceDiffOptions): WorkspaceDiffState {
  const identity = enabled && path ? diffIdentity(host, sessionId, path, staged) : null;
  const key = identity && `${identity}|${refreshKey}`;
  const [loaded, setLoaded] = useState<LoadedDiff | null>(null);

  useEffect(() => {
    if (!key || !identity || !path) {
      setLoaded(null);
      return;
    }
    if (!active) return;
    let cancelled = false;
    void fetchWorkspaceGitDiff(host, token, sessionId, path, staged)
      .then((data) => {
        if (!cancelled) setLoaded((previous) => settleDiff(previous, identity, key, { data }, keepOnRefresh));
      })
      .catch((e) => {
        if (!cancelled) setLoaded((previous) => settleDiff(previous, identity, key, { error: e instanceof Error ? e.message : "Failed to load diff" }, keepOnRefresh));
      });
    return () => {
      cancelled = true;
    };
    // The key carries every input that changes what is read.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, token, active]);

  return useMemo(() => diffStateFor(key, identity, loaded, keepOnRefresh), [key, identity, loaded, keepOnRefresh]);
}
