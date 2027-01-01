"use client";

import { useEffect, useLayoutEffect, useRef, useSyncExternalStore } from "react";

import { fetchEvents } from "../api";
import { arrivedIds, unsentKey, unsentStore, type UnsentMessage } from "../session/unsentStore";
import type { EventRecord } from "../types";

const NONE: readonly UnsentMessage[] = [];

// Drops the messages the transcript holds, however far back: one whose answer was lost may have
// arrived before the loaded events.
export async function reconcileUnsent(host: string, token: string, sessionId: string, signal?: AbortSignal): Promise<void> {
  const messages = unsentStore.list(host, sessionId);
  if (messages.length === 0) return;
  const after = Math.min(...messages.map((message) => message.afterId ?? 0));
  const page = await fetchEvents(host, token, sessionId, { afterId: after, signal });
  unsentStore.confirm(host, sessionId, arrivedIds(page.events));
}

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

  // Asked once; what comes after that the stream brings.
  const asked = useRef("");
  const waiting = loaded && messages.length > 0;
  useEffect(() => {
    const key = unsentKey(host, sessionId);
    if (!waiting || asked.current === key) return;
    const abort = new AbortController();
    reconcileUnsent(host, token, sessionId, abort.signal)
      .then(() => {
        asked.current = key;
      })
      .catch(() => {});
    return () => abort.abort();
  }, [host, token, sessionId, socketOpens, waiting]);

  return loaded ? messages : NONE;
}
