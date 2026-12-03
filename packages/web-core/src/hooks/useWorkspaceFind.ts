"use client";

import { useEffect, useMemo, useState } from "react";

import { fetchWorkspaceFind, type WorkspaceFindMatch } from "../api";
import { FIND_DEBOUNCE_MS } from "../workspace/find";

export interface WorkspaceFindOptions {
  host: string;
  token: string;
  sessionId: string;
  query: string;
  // The search runs again when this changes: the files may have.
  refreshSeq: number;
}

export interface WorkspaceFind {
  matches: WorkspaceFindMatch[];
  truncated: boolean;
  loading: boolean;
  error: string | null;
  // The highlighted result.
  active: number;
  setActive: (index: number) => void;
}

// "Go to file": the server's ranked matches for the query, asked FIND_DEBOUNCE_MS after the last
// keystroke. The previous matches stay up while the next ask is out, and the highlighted result
// starts over only once an answer arrives.
export function useWorkspaceFind({ host, token, sessionId, query, refreshSeq }: WorkspaceFindOptions): WorkspaceFind {
  const [matches, setMatches] = useState<WorkspaceFindMatch[]>([]);
  const [truncated, setTruncated] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [active, setActive] = useState(0);

  useEffect(() => {
    const q = query.trim();
    if (!q) {
      setMatches([]);
      setTruncated(false);
      setError(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    let cancelled = false;
    const handle = window.setTimeout(() => {
      void fetchWorkspaceFind(host, token, sessionId, q)
        .then((result) => {
          if (cancelled) return;
          setMatches(result.matches);
          setTruncated(result.truncated);
          setError(null);
          setActive(0);
        })
        .catch((e) => {
          if (cancelled) return;
          setMatches([]);
          setError(e instanceof Error ? e.message : "Search failed");
        })
        .finally(() => {
          if (!cancelled) setLoading(false);
        });
    }, FIND_DEBOUNCE_MS);
    return () => {
      cancelled = true;
      window.clearTimeout(handle);
    };
  }, [query, host, token, sessionId, refreshSeq]);

  return useMemo(() => ({ matches, truncated, loading, error, active, setActive }), [matches, truncated, loading, error, active]);
}
