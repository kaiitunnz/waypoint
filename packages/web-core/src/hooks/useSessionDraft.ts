"use client";

import { useCallback, useEffect, useRef } from "react";

import { draftStore, DraftWriter } from "../session/draftStore";

export interface SessionDraft {
  // A send has started: its text is not stored while it is out.
  hold: () => void;
  // The send has ended, and whether the text went; `kept` is what the field holds once it is sent. A
  // text that did not go is stored at once, even when the field has gone.
  release: (sent: boolean, kept?: string) => void;
}

// The stored copy of a field's text, which the caller read once when the field mounted. A change
// costs a ref write and a timer reset, with no state and no storage; the store is written after
// a pause, when the field is left, when the page is hidden and on `pagehide`, where iOS drops a
// background app without warning.
export function useSessionDraft(host: string, sessionId: string, draft: string): SessionDraft {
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

  useEffect(() => {
    latest.current = draft;
    writer.current?.set(draft);
  }, [draft]);

  const hold = useCallback(() => writer.current?.hold(), []);
  const release = useCallback((sent: boolean, kept?: string) => writer.current?.release(sent, kept), []);
  return { hold, release };
}
