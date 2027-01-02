"use client";

import { useEffect, useMemo, useSyncExternalStore } from "react";

import { AssistantStore, type AssistantLoad } from "../assistantStore";
import type { AssistantSummary, BackendDescriptor, SessionRecord } from "../types";

export interface UseAssistantParams {
  host: string;
  token: string;
  // Must be stable.
  onAuthFailure?: () => void;
  // The live session list. With it, the assistant is read again when the list names another one.
  sessions?: readonly Pick<SessionRecord, "id" | "source">[] | null;
}

export interface Assistant extends Pick<AssistantStore, "refresh" | "reset" | "attach" | "terminate" | "reattach" | "listThreads"> {
  status: AssistantLoad;
  assistant: AssistantSummary | null;
  backends: BackendDescriptor[];
  // Reads it again, showing the loading state.
  reload: () => Promise<void>;
}

export function useAssistant({ host, token, onAuthFailure, sessions = null }: UseAssistantParams): Assistant {
  const store = useMemo(() => new AssistantStore(host, token, onAuthFailure), [host, token, onAuthFailure]);
  const state = useSyncExternalStore(store.subscribe, store.getState, store.getState);
  useEffect(() => store.connect(), [store]);
  useEffect(() => {
    if (host && token) void store.load();
  }, [store, host, token]);
  useEffect(() => {
    store.noteLiveSessions(sessions);
    // Every new summary is checked against the list, so a late answer needs no further frame.
  }, [store, sessions, state.load, state.assistant]);
  return useMemo(
    () => ({
      status: state.load,
      assistant: state.assistant,
      backends: state.backends,
      reload: store.load,
      refresh: store.refresh,
      reset: store.reset,
      attach: store.attach,
      terminate: store.terminate,
      reattach: store.reattach,
      listThreads: store.listThreads,
    }),
    [state, store],
  );
}
