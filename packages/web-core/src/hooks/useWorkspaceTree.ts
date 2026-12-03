"use client";

import { useCallback, useEffect, useReducer, useRef, useState } from "react";

import { fetchWorkspaceTree, isAuthError, type WorkspaceTreePage } from "../api";
import { ancestorDirs, initialTreeState, refreshLimit, treeReducer, type DirState, type TreeAction, type TreeState } from "../workspace/tree";

export interface WorkspaceTreeOptions {
  host: string;
  token: string;
  sessionId: string;
  // Nothing is read until this is on; it stays loaded after.
  enabled?: boolean;
  // A folder to open the way to and mark, again whenever `revealSeq` changes. Empty or null marks nothing.
  revealPath?: string | null;
  revealSeq?: number;
  // Every open folder is read again when this changes, keeping what is open and selected.
  refreshSeq?: number;
  onRootLoaded?: (root: WorkspaceTreePage["root"]) => void;
  onAuthError?: () => void;
}

export interface WorkspaceTree {
  dirs: ReadonlyMap<string, DirState>;
  expanded: ReadonlySet<string>;
  // The folder a reveal marked, until the next click in the tree.
  activeReveal: string | null;
  toggleDir: (dir: string) => void;
  loadMore: (dir: string, offset: number) => void;
  // Reads a folder again, as after a failed read.
  reload: (dir: string) => void;
  clearReveal: () => void;
}

// The lazily loaded folder tree of a session's workspace. Decisions (is it cached, is a request out)
// read the latest state synchronously, so two quick taps cannot start two requests.
export function useWorkspaceTree({
  host,
  token,
  sessionId,
  enabled = true,
  revealPath,
  revealSeq,
  refreshSeq,
  onRootLoaded,
  onAuthError,
}: WorkspaceTreeOptions): WorkspaceTree {
  const [state, dispatchState] = useReducer(treeReducer, undefined, initialTreeState);
  const latest = useRef<TreeState>(state);
  const [activeReveal, setActiveReveal] = useState<string | null>(null);
  // Answers for a session or host the tree has since left are dropped.
  const generation = useRef(0);
  const callbacks = useRef({ onRootLoaded, onAuthError });
  useEffect(() => {
    callbacks.current = { onRootLoaded, onAuthError };
  });

  const dispatch = useCallback((action: TreeAction) => {
    latest.current = treeReducer(latest.current, action);
    dispatchState(action);
  }, []);

  const fail = useCallback((e: unknown) => {
    if (isAuthError(e)) callbacks.current.onAuthError?.();
    return e instanceof Error ? e.message : "Failed to load";
  }, []);

  const fetchDir = useCallback(
    async (dir: string, limit?: number) => {
      const mine = generation.current;
      dispatch({ type: "load-start", dir });
      try {
        const page = await fetchWorkspaceTree(host, token, sessionId, dir, { limit });
        if (generation.current !== mine) return;
        if (dir === "") callbacks.current.onRootLoaded?.(page.root);
        dispatch({ type: "load-ok", dir, page: { entries: page.entries, overflow: page.overflow } });
      } catch (e) {
        if (generation.current !== mine) return;
        dispatch({ type: "load-fail", dir, error: fail(e) });
      }
    },
    [host, token, sessionId, dispatch, fail],
  );

  const loadMore = useCallback(
    async (dir: string, offset: number): Promise<void> => {
      if (latest.current.dirs.get(dir)?.loading) return;
      const mine = generation.current;
      dispatch({ type: "more-start", dir });
      try {
        const page = await fetchWorkspaceTree(host, token, sessionId, dir, { offset });
        if (generation.current !== mine) return;
        dispatch({ type: "more-ok", dir, page: { entries: page.entries, overflow: page.overflow } });
      } catch (e) {
        if (generation.current !== mine) return;
        dispatch({ type: "more-fail", dir, error: fail(e) });
      }
    },
    [host, token, sessionId, dispatch, fail],
  );

  // A new session or host starts the tree over from its root.
  useEffect(() => {
    if (!enabled) return;
    generation.current += 1;
    latest.current = initialTreeState();
    dispatch({ type: "reset" });
    setActiveReveal(null);
    void fetchDir("");
  }, [host, token, sessionId, enabled, dispatch, fetchDir]);

  // A reveal opens every folder on the way, reading those not yet read.
  useEffect(() => {
    if (!enabled) return;
    if (revealPath == null || revealPath === "") {
      setActiveReveal(null);
      return;
    }
    const chain = ancestorDirs(revealPath);
    dispatch({ type: "expand", dirs: chain });
    for (const dir of chain) {
      if (!latest.current.dirs.has(dir)) void fetchDir(dir);
    }
    setActiveReveal(revealPath);
    // `revealSeq` repeats a reveal of the same path; the folder reads use the state as it stands.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [revealPath, revealSeq, enabled]);

  // A refresh reads every open folder again, asking for as many entries as it showed.
  const refreshed = useRef(refreshSeq);
  useEffect(() => {
    if (!enabled || refreshSeq === refreshed.current) return;
    refreshed.current = refreshSeq;
    for (const dir of latest.current.expanded) {
      void fetchDir(dir, refreshLimit(latest.current.dirs.get(dir)?.entries.length ?? 0));
    }
    // `fetchDir` and `latest` are read as they stand; only `refreshSeq` triggers a refresh.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refreshSeq, enabled]);

  const toggleDir = useCallback(
    (dir: string) => {
      setActiveReveal(null);
      const wasOpen = latest.current.expanded.has(dir);
      dispatch({ type: "toggle", dir });
      if (!wasOpen && !latest.current.dirs.has(dir)) void fetchDir(dir);
    },
    [dispatch, fetchDir],
  );

  const loadMoreStable = useCallback((dir: string, offset: number) => void loadMore(dir, offset), [loadMore]);
  const clearReveal = useCallback(() => setActiveReveal(null), []);

  const reload = useCallback((dir: string) => void fetchDir(dir, refreshLimit(latest.current.dirs.get(dir)?.entries.length ?? 0)), [fetchDir]);

  return {
    dirs: state.dirs,
    expanded: state.expanded,
    activeReveal,
    toggleDir,
    loadMore: loadMoreStable,
    reload,
    clearReveal,
  };
}
