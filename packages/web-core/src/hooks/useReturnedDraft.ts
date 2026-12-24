"use client";

import { useEffect, useState } from "react";

import { draftStore } from "../session/draftStore";
import { openComposer } from "../session/returnedInput";

// A field's text for a composer that keeps no stored draft. It opens with text an agent handed back
// while it was closed, takes such text while it is open and empty, and drops the stored copy once the
// field is emptied or sent. The caller mounts the field again for another session.
export function useReturnedDraft(host: string, sessionId: string) {
  const [draft, setDraft] = useState(() => draftStore.readReturned(host, sessionId));

  useEffect(() => openComposer(host, sessionId, (text) => setDraft((current) => current || text)), [host, sessionId]);

  useEffect(() => {
    if (draft === "") draftStore.clearReturned(host, sessionId);
  }, [host, sessionId, draft]);

  return [draft, setDraft] as const;
}
