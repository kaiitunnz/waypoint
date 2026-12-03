"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { fetchWorkspaceFile, type WorkspaceFile } from "../api";

export interface WorkspaceFileState {
  openPath: string | null;
  data: WorkspaceFile | null;
  loading: boolean;
  error: string | null;
  openFile: (path: string) => Promise<void>;
  // Reads the open file again without a loading state; the content is replaced only where its
  // modification time or size changed, so a refresh that finds nothing new leaves the reader's place.
  silentRefresh: () => Promise<void>;
  reset: () => void;
}

export function keepIfUnchanged(prev: WorkspaceFile | null, next: WorkspaceFile): WorkspaceFile {
  return prev && prev.mtime === next.mtime && prev.size === next.size ? prev : next;
}

// The file open in the preview. Only the latest request lands: a slow answer for a file the reader
// has since left cannot replace the one on screen.
export function useWorkspaceFile(host: string, token: string, sessionId: string): WorkspaceFileState {
  const [openPath, setOpenPath] = useState<string | null>(null);
  const [data, setData] = useState<WorkspaceFile | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const latest = useRef<string | null>(null);

  const openFile = useCallback(
    async (path: string) => {
      latest.current = path;
      setOpenPath(path);
      setData(null);
      setError(null);
      setLoading(true);
      try {
        const file = await fetchWorkspaceFile(host, token, sessionId, path);
        if (latest.current !== path) return;
        setData(file);
      } catch (e) {
        if (latest.current !== path) return;
        setError(e instanceof Error ? e.message : "Failed to load file");
      } finally {
        if (latest.current === path) setLoading(false);
      }
    },
    [host, token, sessionId],
  );

  const silentRefresh = useCallback(async () => {
    const path = latest.current;
    if (!path) return;
    try {
      const file = await fetchWorkspaceFile(host, token, sessionId, path);
      if (latest.current !== path) return;
      setData((prev) => keepIfUnchanged(prev, file));
    } catch {
      // A transient failure leaves the content in place.
    }
  }, [host, token, sessionId]);

  const reset = useCallback(() => {
    latest.current = null;
    setOpenPath(null);
    setData(null);
    setError(null);
    setLoading(false);
  }, []);

  // Another session has none of this one's files.
  useEffect(() => reset, [host, token, sessionId, reset]);

  return useMemo(() => ({ openPath, data, loading, error, openFile, silentRefresh, reset }), [openPath, data, loading, error, openFile, silentRefresh, reset]);
}
