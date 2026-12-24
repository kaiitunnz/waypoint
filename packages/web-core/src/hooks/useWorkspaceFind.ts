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
  trackOpenings,
  type FindView,
  type IgnoredAnswer,
} from "../workspace/find";

export interface WorkspaceFindOptions {
  host: string;
  token: string;
  sessionId: string;
  query: string;
  // Whether the panel is on screen. Each return lists the ignored files again.
  active: boolean;
  // The search runs again, over a fresh listing, when this changes: the files may have.
  refreshSeq: number;
}

export interface WorkspaceFind extends FindView {
  // Whether more matched than `matches` holds.
  truncated: boolean;
  error: string | null;
  // The highlighted row of `rows`.
  active: number;
  // Highlights a row from the keyboard.
  move: (index: number) => void;
  moveSeq: number;
}

// "Go to file": the server's ranked matches for the query and the ignored files that match, asked
// after a debounce. The previous matches stay up while the next ask is out, and the highlight starts
// over on a normal answer.
export function useWorkspaceFind({ host, token, sessionId, query, active, refreshSeq }: WorkspaceFindOptions): WorkspaceFind {
  const [state, dispatch] = useReducer(findReducer, INITIAL_FIND_STATE);
  const [loading, setLoading] = useState(false);
  // `Math.random` since `randomUUID` needs a secure origin.
  const [mount] = useState(() => Math.random().toString(36).slice(2, 10));
  const [openings, setOpenings] = useState({ active, count: 0 });
  const nowOpen = trackOpenings(openings, active);
  if (nowOpen !== openings) setOpenings(nowOpen);
  // Requests with the same value share one listing of the ignored files.
  const listing = `${mount}.${nowOpen.count}.${refreshSeq}`;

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
    // Only the ignored ask is aborted: asks waiting on a first listing would fill the browser's
    // connections and stall the normal search.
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
      error: state.error,
      active: state.active,
      move,
      moveSeq: state.moveSeq,
    }),
    [state, loading, move],
  );
}
