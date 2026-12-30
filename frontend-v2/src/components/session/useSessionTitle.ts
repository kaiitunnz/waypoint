"use client";

import { useEffect } from "react";

import { useTitleEdit } from "@waypoint/web-core/hooks/useTitleEdit";
import type { SessionRecord } from "@waypoint/web-core/types";

export interface SessionTitleSource {
  session: SessionRecord | null;
  agentName: string;
  rename: (session: SessionRecord, title: string) => Promise<void>;
}

interface Options extends SessionTitleSource {
  // The screen has a heading of its own, so the title is neither edited nor made the document's.
  fixed?: boolean;
}

// For the header that shows the title: its draft stays there, so typing renders the header alone.
export function useSessionTitle({ session, agentName, rename, fixed = false }: Options) {
  const edit = useTitleEdit(fixed ? null : session, rename);
  const title = edit?.title;
  useEffect(() => {
    if (!session || fixed) return;
    const previous = document.title;
    document.title = `${agentName} · ${title}`;
    return () => {
      document.title = previous;
    };
  }, [session, title, agentName, fixed]);
  return { title: title || "Session", edit };
}
