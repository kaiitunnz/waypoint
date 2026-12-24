"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { draftStore } from "../session/draftStore";
import { DraftWriter } from "../session/draftWriter";
import { openComposer } from "../session/returnedInput";

// A field's text with its stored copy. The text is read once when the field mounts, so the caller mounts
// the field again for another session. A change costs a ref write and a timer reset, with no storage; the
// store is written after a pause, when the field is left, when the page is hidden and on `pagehide` (iOS
// drops a background app without warning). `hold` and `release` bracket a send: its text stays out of
// storage while it is out, and `release` says whether it went (see `DraftWriter`).
export function useSessionDraft(host: string, sessionId: string) {
  const [draft, setDraft] = useState(() => draftStore.read(host, sessionId));
  const latest = useRef(draft);
  const writer = useRef<DraftWriter | null>(null);

  useEffect(() => {
    const own = new DraftWriter(draftStore, host, sessionId, latest.current);
    writer.current = own;
    const flush = () => own.flush();
    const onVisibility = () => {
      if (document.visibilityState === "hidden") own.flush();
    };
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("pagehide", flush);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("pagehide", flush);
      own.dispose();
    };
  }, [host, sessionId]);

  useEffect(() => openComposer(host, sessionId, (text) => setDraft((current) => current || text)), [host, sessionId]);

  useEffect(() => {
    latest.current = draft;
    writer.current?.set(draft);
  }, [draft]);

  const hold = useCallback(() => writer.current?.hold(), []);
  const release = useCallback((sent: boolean, kept?: string) => writer.current?.release(sent, kept), []);
  return { draft, setDraft, hold, release };
}
