"use client";

import { useCallback, useEffect, useState } from "react";

import { forkSession } from "@waypoint/web-core/api";
import { ComposerHandoff } from "@waypoint/web-core/session/composerHandoff";
import { draftStore } from "@waypoint/web-core/session/draftStore";
import { sessionHref } from "@waypoint/web-core/shellNav";
import type { ForkPoints } from "@waypoint/web-core/types";

import { useErrorDialogs } from "@/components/errors/ErrorDialogs";
import { useFormFailure } from "@/components/errors/useFormFailure";
import { usePointerUI } from "@/lib/layout";
import { useServerRouter } from "@/lib/server-router";
import { useShellData } from "@/lib/shell-data";
import { useMountedRef } from "@/lib/useMountedRef";

// What gives a fork's message box the focus, held until its screen opens. Each fork has its own, so
// no other box takes it, and leaving a box hands nothing on.
const opening = new Map<string, ComposerHandoff>();
// Two servers can hold sessions of the same id.
const openingKey = (host: string, sessionId: string) => `${host} ${sessionId}`;

interface ForkThen {
  // Unsent text for the fork's message box.
  draft?: string;
  beforeOpen?: () => void;
}

// Forks ``sessionId`` and opens the fork, whose message box takes the focus on a pointer client.
// A person who has left meanwhile stays where they went. False when the fork failed.
export function useForkSession(sessionId: string) {
  const { host, token, serverRef } = useShellData();
  const router = useServerRouter();
  const { say, clear } = useFormFailure(`fork:${sessionId}`);
  const { connected } = useErrorDialogs();
  const pointer = usePointerUI();
  const mounted = useMountedRef();
  return useCallback(
    async (points: ForkPoints | undefined, { draft, beforeOpen }: ForkThen = {}): Promise<boolean> => {
      const handoff = new ComposerHandoff();
      clear();
      try {
        const made = await connected(() => handoff.duringReplacement(sessionId, pointer, () => forkSession(host, token, sessionId, points)), { verb: "fork" });
        if (draft !== undefined) draftStore.write(host, made.id, draft);
        if (!mounted.current) return true;
        opening.set(openingKey(host, made.id), handoff);
        beforeOpen?.();
        router.push(sessionHref(made.id, serverRef));
        return true;
      } catch (error) {
        say(error, { title: "Session not forked" });
        return false;
      }
    },
    [sessionId, host, token, serverRef, router, say, clear, connected, pointer, mounted],
  );
}

// The handoff left for the screen of ``sessionId``, for as long as that screen is up.
export function useForkHandoff(sessionId: string): ComposerHandoff | undefined {
  const { host } = useShellData();
  const [handoff] = useState(() => opening.get(openingKey(host, sessionId)));
  useEffect(() => {
    opening.delete(openingKey(host, sessionId));
  }, [host, sessionId]);
  return handoff;
}
