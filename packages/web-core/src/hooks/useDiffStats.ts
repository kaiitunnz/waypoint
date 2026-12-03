"use client";

import { useEffect, useMemo, useRef } from "react";

import { fetchWorkspaceGitDiff } from "../api";
import { createDiffStatsLoader, type DiffStatsLoader } from "../workspace/diffStats";

export type DiffStats = Pick<DiffStatsLoader, "get" | "request" | "release" | "record" | "subscribe">;

// ±counts for the Changes rows, read by `createDiffStatsLoader`. A new `refreshKey` marks every count out of date.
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
  const first = useRef(true);
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    loader.invalidate();
  }, [loader, refreshKey]);

  return useMemo(
    () => ({ get: loader.get, request: loader.request, release: loader.release, record: loader.record, subscribe: loader.subscribe }),
    [loader],
  );
}
