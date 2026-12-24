"use client";

import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";

import { fetchWorkspaceFind, fetchWorkspaceFindIgnored } from "../api";
import {
  FIND_DEBOUNCE_MS,
  findReducer,
  findView,
  ignoredFailure,
  INITIAL_FIND_STATE,
  runFindAsks,
  type FindView,
  type IgnoredAnswer,
} from "../workspace/find";

export interface WorkspaceFindOptions {
  host: string;
  token: string;
  sessionId: string;
  query: string;
  // Which listing of the ignored files to search. A new value searches again and lists them again:
  // the files may have changed.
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
export function useWorkspaceFind({ host, token, sessionId, query, listing }: WorkspaceFindOptions): WorkspaceFind {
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
          if (!signal.aborted) dispatch({ type: "answer", answer: { query: q, listing, matches, truncated } });
        })
        .catch((e) => {
          if (!signal.aborted) dispatch({ type: "error", message: e instanceof Error ? e.message : "Search failed" });
        })
        .finally(() => {
          if (!signal.aborted) setLoading(false);
        });

    const askIgnored = () => {
      if (signal.aborted) return;
      const answer = (result: Omit<IgnoredAnswer, "query" | "listing">) => {
        if (signal.aborted) return;
        listed.current = asked;
        dispatch({ type: "ignored", answer: { query: q, listing, ...result } });
      };
      void fetchWorkspaceFindIgnored(host, token, sessionId, q, listing, signal)
        .then((result) => answer({ ...result, failure: null }))
        .catch((e) => answer({ matches: [], truncated: false, capped: false, failure: ignoredFailure(e) }));
    };

    const handle = window.setTimeout(() => runFindAsks(askMatches, askIgnored, listed.current === asked), FIND_DEBOUNCE_MS);
    return () => {
      overtaken.abort();
      window.clearTimeout(handle);
    };
  }, [query, host, token, sessionId, listing]);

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
