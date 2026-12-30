"use client";

import { useEffect, useState } from "react";

import type { ComposerHandoff } from "@waypoint/web-core/session/composerHandoff";

// What gives a fork's message box the focus, held until its screen opens. Each fork has its own, so
// no other box takes it, and leaving a box hands nothing on.
const opening = new Map<string, ComposerHandoff>();

export function handToFork(sessionId: string, handoff: ComposerHandoff): void {
  opening.set(sessionId, handoff);
}

// The handoff left for the screen of ``sessionId``, for as long as that screen is up.
export function useForkHandoff(sessionId: string): ComposerHandoff | undefined {
  const [handoff] = useState(() => opening.get(sessionId));
  useEffect(() => {
    opening.delete(sessionId);
  }, [sessionId]);
  return handoff;
}
