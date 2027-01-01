"use client";

import { useEffect, useLayoutEffect, useSyncExternalStore } from "react";

import { fetchEvents } from "../api";
import { arrivedIds, unsentStore, type UnsentMessage } from "../session/unsentStore";
import type { EventRecord } from "../types";

const NONE: readonly UnsentMessage[] = [];

interface Options {
  host: string;
  token: string;
  sessionId: string;
  // The events the transcript renders, so a message leaves as its event shows.
  events: readonly EventRecord[];
  loaded: boolean;
  // The stream's `socketOpens`: one that failed to ask the server asks again.
  socketOpens: number;
}

// The session's messages that did not go out, once its transcript is there to hold them.
export function useUnsentMessages({ host, token, sessionId, events, loaded, socketOpens }: Options): readonly UnsentMessage[] {
  const messages = useSyncExternalStore(
    unsentStore.subscribe,
    () => unsentStore.list(host, sessionId),
    () => NONE,
  );

  // Before paint, so a message and its event never show together.
  useLayoutEffect(() => {
    unsentStore.confirm(host, sessionId, arrivedIds(events));
  }, [host, sessionId, events, messages]);

  // A message whose answer was lost may have arrived further back than the loaded events.
  const waiting = loaded && messages.length > 0;
  useEffect(() => {
    if (!waiting) return;
    const after = Math.min(...unsentStore.list(host, sessionId).map((message) => message.after ?? 0));
    const abort = new AbortController();
    fetchEvents(host, token, sessionId, { afterId: after, signal: abort.signal })
      .then((page) => unsentStore.confirm(host, sessionId, arrivedIds(page.events)))
      .catch(() => {});
    return () => abort.abort();
  }, [host, token, sessionId, socketOpens, waiting]);

  return loaded ? messages : NONE;
}
