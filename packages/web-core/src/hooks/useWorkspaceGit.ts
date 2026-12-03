"use client";

import { useEffect, useState } from "react";

import { fetchWorkspaceGitStatus, type WorkspaceGitStatus } from "../api";

export interface WorkspaceGitOptions {
  host: string;
  token: string;
  sessionId: string;
  // The status is read again when this changes.
  refreshKey: string | number;
  enabled?: boolean;
  // A failed read keeps the last status instead of clearing it.
  keepOnError?: boolean;
}

export interface WorkspaceGit {
  // Null while loading, after a failed read (unless `keepOnError`) and for another session's result.
  status: WorkspaceGitStatus | null;
  // An answer, or a failure, has arrived for the current `refreshKey` of this session.
  settled: boolean;
}

// Whether `loaded` is an answer for this session to the read made for `refreshKey`.
export function readSettled(loaded: { sessionId: string; key: string | number } | null, sessionId: string, refreshKey: string | number): boolean {
  return loaded?.sessionId === sessionId && loaded.key === refreshKey;
}

export function useWorkspaceGit({ host, token, sessionId, refreshKey, enabled = true, keepOnError = false }: WorkspaceGitOptions): WorkspaceGit {
  const [loaded, setLoaded] = useState<{ sessionId: string; key: string | number; status: WorkspaceGitStatus | null } | null>(null);

  useEffect(() => {
    if (!enabled) return;
    // Drops a response that arrives after a later request was issued.
    let current = true;
    fetchWorkspaceGitStatus(host, token, sessionId)
      .then((status) => {
        if (current) setLoaded({ sessionId, key: refreshKey, status });
      })
      .catch(() => {
        if (!current) return;
        setLoaded((prev) => ({ sessionId, key: refreshKey, status: keepOnError && prev?.sessionId === sessionId ? prev.status : null }));
      });
    return () => {
      current = false;
    };
  }, [host, token, sessionId, refreshKey, enabled, keepOnError]);

  const mine = loaded?.sessionId === sessionId;
  return { status: mine ? loaded.status : null, settled: readSettled(loaded, sessionId, refreshKey) };
}
