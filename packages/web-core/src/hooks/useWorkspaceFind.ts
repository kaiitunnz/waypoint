"use client";

import { useCallback, useEffect, useMemo, useReducer, useState } from "react";

import { ApiError, fetchWorkspaceFind, fetchWorkspaceFindIgnored } from "../api";
import { FIND_DEBOUNCE_MS, findReducer, findView, INITIAL_FIND_STATE, type FindView } from "../workspace/find";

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
// keystroke, with the ignored files that match asked for beside them. The previous matches stay up
// while the next ask is out, and the highlighted result starts over only once an answer arrives.
export function useWorkspaceFind({ host, token, sessionId, query, refreshSeq, listing }: WorkspaceFindOptions): WorkspaceFind {
  const [state, dispatch] = useReducer(findReducer, INITIAL_FIND_STATE);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    dispatch({ type: "reset" });
  }, [host, sessionId]);

  useEffect(() => {
    const q = query.trim();
    if (!q) {
      dispatch({ type: "reset" });
      setLoading(false);
      return;
    }
    setLoading(true);
    let cancelled = false;
    const handle = window.setTimeout(() => {
      void fetchWorkspaceFind(host, token, sessionId, q)
        .then(({ matches, truncated }) => {
          if (cancelled) return;
          dispatch({ type: "answer", answer: { query: q, matches, truncated } });
        })
        .catch((e) => {
          if (cancelled) return;
          dispatch({ type: "error", message: e instanceof Error ? e.message : "Search failed" });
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

  // The first listing takes seconds. An ask that is overtaken is aborted, since asks left waiting
  // would fill the browser's connections to the host and hold up the normal search.
  useEffect(() => {
    const q = query.trim();
    if (!q) return;
    const controller = new AbortController();
    const handle = window.setTimeout(() => {
      void fetchWorkspaceFindIgnored(host, token, sessionId, q, listing, controller.signal)
        .then(({ matches, truncated, capped }) => {
          if (controller.signal.aborted) return;
          dispatch({ type: "ignored", answer: { query: q, matches, truncated, capped, failure: null } });
        })
        .catch((e) => {
          if (controller.signal.aborted) return;
          const failure = e instanceof ApiError && e.status === 404 ? "unsupported" : "error";
          dispatch({ type: "ignored", answer: { query: q, matches: [], truncated: false, capped: false, failure } });
        });
    }, FIND_DEBOUNCE_MS);
    return () => {
      controller.abort();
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
