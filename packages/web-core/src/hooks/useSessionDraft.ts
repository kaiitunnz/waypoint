"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { draftKey, draftStore } from "../session/draftStore";
import { draftNameFor, openingDraft } from "../session/openingDraft";
import { DraftWriter } from "../session/draftWriter";
import { watchDraft } from "../session/liveDrafts";
import { openComposer } from "../session/returnedInput";

// A field's text with its stored copy. The text is read once when the field mounts, so the caller mounts
// the field again for another session. A change costs a ref write and a timer reset, with no storage; the
// store is written after a pause, when the field is left, when the page is hidden and on `pagehide` (iOS
// drops a background app without warning). `hold` and `release` bracket a send: its text stays out of
// storage while it is out, and `release` says whether it went (see `DraftWriter`). A `draftName` keeps the text
// under another name than the session, so it stays in the field when the session behind it is replaced.
export function useSessionDraft(host: string, sessionId: string, draftName: string | null) {
  const storeKey = draftNameFor(draftName, sessionId);
  const [draft, setDraft] = useState(() => openingDraft(draftStore, host, sessionId, storeKey));
  const latest = useRef(draft);
  const writer = useRef<DraftWriter | null>(null);

  useEffect(() => watchDraft(draftKey(host, storeKey), () => latest.current), [host, storeKey]);

  useEffect(() => {
    const own = new DraftWriter(draftStore, host, storeKey, latest.current);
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
  }, [host, storeKey]);

  useEffect(() => openComposer(host, sessionId, setDraft), [host, sessionId]);

  useEffect(() => {
    latest.current = draft;
    writer.current?.set(draft);
  }, [draft]);

  const hold = useCallback(() => writer.current?.hold(), []);
  const release = useCallback((sent: boolean, kept?: string) => writer.current?.release(sent, kept), []);
  return { draft, setDraft, hold, release };
}
