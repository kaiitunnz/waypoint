"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";

import { forkSession, isAuthError } from "@waypoint/web-core/api";
import { ConnectCancelled, errorSentence, refusalKind } from "@waypoint/web-core/errors";
import { ComposerHandoff } from "@waypoint/web-core/session/composerHandoff";
import { draftStore } from "@waypoint/web-core/session/draftStore";
import type { ForkPoints } from "@waypoint/web-core/types";

import { useErrorDialogs } from "@/components/errors/ErrorDialogs";
import { usePointerUI } from "@/lib/layout";
import { useShellData } from "@/lib/shell-data";
import { useFailureToast } from "@/lib/useFailureToast";
import { useMountedRef } from "@/lib/useMountedRef";

// What gives a fork's message box the focus, held until its screen opens. Each fork has its own, so
// no other box takes it, and leaving a box hands nothing on.
const opening = new Map<string, ComposerHandoff>();

interface ForkThen {
  // Unsent text for the fork's message box.
  draft?: string;
  beforeOpen?: () => void;
}

// Forks ``sessionId`` and opens the fork, whose message box takes the focus on a pointer client.
// A person who has left meanwhile stays where they went. False when the fork failed.
export function useForkSession(sessionId: string) {
  const { host, token } = useShellData();
  const router = useRouter();
  const reportFailure = useFailureToast();
  const { connected, refuse } = useErrorDialogs();
  const pointer = usePointerUI();
  const mounted = useMountedRef();
  return useCallback(
    async (points: ForkPoints | undefined, { draft, beforeOpen }: ForkThen = {}): Promise<boolean> => {
      const handoff = new ComposerHandoff();
      try {
        const made = await connected(() => handoff.duringReplacement(sessionId, pointer, () => forkSession(host, token, sessionId, points)), { verb: "fork" });
        if (draft !== undefined) draftStore.write(host, made.id, draft);
        if (!mounted.current) return true;
        opening.set(made.id, handoff);
        beforeOpen?.();
        router.push(`/session/${made.id}`);
        return true;
      } catch (error) {
        if (error instanceof ConnectCancelled) return false;
        // A refusal is answered where it was asked; a failure may go through on another try.
        if (refusalKind(error) && !isAuthError(error)) refuse({ title: "Session not forked", detail: errorSentence(error, "Couldn't fork the session") });
        else reportFailure(error, "Couldn't fork the session");
        return false;
      }
    },
    [sessionId, host, token, router, reportFailure, connected, refuse, pointer, mounted],
  );
}

// The handoff left for the screen of ``sessionId``, for as long as that screen is up.
export function useForkHandoff(sessionId: string): ComposerHandoff | undefined {
  const [handoff] = useState(() => opening.get(sessionId));
  useEffect(() => {
    opening.delete(sessionId);
  }, [sessionId]);
  return handoff;
}
