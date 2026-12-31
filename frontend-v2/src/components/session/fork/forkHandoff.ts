"use client";

import { useEffect, useState } from "react";

import { ComposerHandoff } from "@waypoint/web-core/session/composerHandoff";
import type { SessionRecord } from "@waypoint/web-core/types";

// What gives a fork's message box the focus, held until its screen opens. Each fork has its own, so
// no other box takes it, and leaving a box hands nothing on.
const opening = new Map<string, ComposerHandoff>();

// Forks ``sessionId`` through ``call``. A caller that goes on to the fork calls ``handOver`` first,
// which has its message box take the focus on a pointer client.
export async function forkForFocus(sessionId: string, pointer: boolean, call: () => Promise<SessionRecord>) {
  const handoff = new ComposerHandoff();
  const made = await handoff.duringReplacement(sessionId, pointer, call);
  return { made, handOver: () => void opening.set(made.id, handoff) };
}

// The handoff left for the screen of ``sessionId``, for as long as that screen is up.
export function useForkHandoff(sessionId: string): ComposerHandoff | undefined {
  const [handoff] = useState(() => opening.get(sessionId));
  useEffect(() => {
    opening.delete(sessionId);
  }, [sessionId]);
  return handoff;
}
