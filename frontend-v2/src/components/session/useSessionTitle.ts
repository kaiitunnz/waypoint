"use client";

import { useEffect } from "react";

import { useTitleEdit } from "@waypoint/web-core/hooks/useTitleEdit";
import type { SessionRecord } from "@waypoint/web-core/types";

export interface SessionTitleSource {
  session: SessionRecord | null;
  agentName: string;
  rename: (session: SessionRecord, title: string) => Promise<void>;
}

// For the header that shows the title: its draft stays there, so typing renders the header alone. A header with a
// heading of its own passes no session, so no title is edited or made the document's.
export function useSessionTitle({ session, agentName, rename }: SessionTitleSource) {
  const edit = useTitleEdit(session, rename);
  const title = edit?.title;
  useEffect(() => {
    if (!session) return;
    const previous = document.title;
    document.title = `${agentName} · ${title}`;
    return () => {
      document.title = previous;
    };
  }, [session, title, agentName]);
  return { title: title || "Session", edit };
}
