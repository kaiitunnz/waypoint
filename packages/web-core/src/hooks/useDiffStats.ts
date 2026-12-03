"use client";

import { useCallback, useEffect, useMemo, useRef, useSyncExternalStore } from "react";

import { fetchWorkspaceGitDiff } from "../api";
import { createDiffStatsLoader, type DiffStat, type DiffStatRef, type DiffStatsLoader } from "../workspace/diffStats";

export interface DiffStats {
  // The counts known for a changed file's diff; undefined until read, null where there are none.
  get: (ref: DiffStatRef) => DiffStat | null | undefined;
  request: (ref: DiffStatRef) => void;
  release: (ref: DiffStatRef) => void;
  // A diff the preview already read, which spares a second fetch of the same whole-file diff.
  record: (ref: DiffStatRef, stat: DiffStat) => void;
  // Changes whenever a count may have changed, so what holds this object sees it.
  version: number;
}

// ±counts for the Changes rows. The status endpoint has none, so a row's counts are read from its diff,
// a few at a time and only for rows asked about. a new `refreshKey` marks everything out of date.
export function useDiffStats(host: string, token: string, sessionId: string, refreshKey: string | number): DiffStats {
  const loader = useMemo<DiffStatsLoader>(
    () =>
      createDiffStatsLoader(async ({ path, staged }) => {
        const preview = await fetchWorkspaceGitDiff(host, token, sessionId, path, staged);
        const file = preview?.files[0];
        return file ? { additions: file.additions, deletions: file.deletions } : null;
      }),
    [host, token, sessionId],
  );
  const version = useSyncExternalStore(loader.subscribe, loader.version, loader.version);

  const first = useRef(true);
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    loader.invalidate();
  }, [loader, refreshKey]);

  const record = useCallback((ref: DiffStatRef, stat: DiffStat) => loader.record(ref, stat), [loader]);
  return { get: loader.get, request: loader.request, release: loader.release, record, version };
}
