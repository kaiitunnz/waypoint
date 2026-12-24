"use client";

import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";

import { ApiError, fetchWorkspaceFind, fetchWorkspaceFindIgnored } from "../api";
import { FIND_DEBOUNCE_MS, findReducer, findView, INITIAL_FIND_STATE, type FindView, type IgnoredAnswer } from "../workspace/find";

export interface WorkspaceFindOptions {
  host: string;
  token: string;
  sessionId: string;
  query: string;
  // The search runs again when this changes: the files may have.
  refreshSeq: number;
  // Which listing of the ignored files to search: a new value lists them again.
  listing: string;
}

export interface WorkspaceFind extends FindView {
  // Whether more matched than `matches` holds.
  truncated: boolean;
  loading: boolean;
  error: string | null;
  // The highlighted row of `rows`.
  active: number;
  // Highlights a row from the keyboard.
  move: (index: number) => void;
  moveSeq: number;
}

// "Go to file": the server's ranked matches for the query, asked FIND_DEBOUNCE_MS after the last
// keystroke, and the ignored files that match, asked for apart. The previous matches stay up while
// the next ask is out, and the highlighted result starts over only once a normal answer arrives.
export function useWorkspaceFind({ host, token, sessionId, query, refreshSeq, listing }: WorkspaceFindOptions): WorkspaceFind {
  const [state, dispatch] = useReducer(findReducer, INITIAL_FIND_STATE);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    dispatch({ type: "reset" });
  }, [host, sessionId]);

  // The listing of ignored files that has answered once, after which asking it costs only a ranking.
  const listed = useRef<string | null>(null);

  useEffect(() => {
    const q = query.trim();
    if (!q) {
      dispatch({ type: "reset" });
      setLoading(false);
      return;
    }
    setLoading(true);
    // Drops an overtaken ask, and aborts the one for ignored files: asks left waiting on a first
    // listing would fill the browser's connections to the host and hold up the normal search.
    const overtaken = new AbortController();
    const { signal } = overtaken;
    const asked = `${host} ${sessionId} ${listing}`;

    const askMatches = () =>
      fetchWorkspaceFind(host, token, sessionId, q)
        .then(({ matches, truncated }) => {
          if (!signal.aborted) dispatch({ type: "answer", answer: { query: q, matches, truncated } });
        })
        .catch((e) => {
          if (!signal.aborted) dispatch({ type: "error", message: e instanceof Error ? e.message : "Search failed" });
        })
        .finally(() => {
          if (!signal.aborted) setLoading(false);
        });

    const askIgnored = () => {
      if (signal.aborted) return;
      const answer = (result: Omit<IgnoredAnswer, "query">) => {
        if (signal.aborted) return;
        listed.current = asked;
        dispatch({ type: "ignored", answer: { query: q, ...result } });
      };
      void fetchWorkspaceFindIgnored(host, token, sessionId, q, listing, signal)
        .then((result) => answer({ ...result, failure: null }))
        .catch((e) => {
          const failure = e instanceof ApiError && e.status === 404 ? "unsupported" : "error";
          answer({ matches: [], truncated: false, capped: false, failure });
        });
    };

    const handle = window.setTimeout(() => {
      // The two searches run together only while the files are being listed: ranking them beside
      // the normal search would slow it, and their group waits for it in any case.
      if (listed.current === asked) void askMatches().then(askIgnored);
      else {
        void askMatches();
        askIgnored();
      }
    }, FIND_DEBOUNCE_MS);
    return () => {
      overtaken.abort();
      window.clearTimeout(handle);
    };
  }, [query, host, token, sessionId, refreshSeq, listing]);

  const move = useCallback((index: number) => dispatch({ type: "move", index }), []);

  return useMemo(
    () => ({
      ...findView(state, loading),
      truncated: state.answer?.truncated ?? false,
      loading,
      error: state.error,
      active: state.active,
      move,
      moveSeq: state.moveSeq,
    }),
    [state, loading, move],
  );
}
