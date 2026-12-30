"use client";

import { useCallback, useRef } from "react";

import { isAuthError } from "@waypoint/web-core/api";
import type { BackendCatalog } from "@waypoint/web-core/backends";
import type { OptimisticSends } from "@waypoint/web-core/hooks/useOptimisticSends";
import { deliverInput } from "@waypoint/web-core/sessionDelivery";
import type { SessionRecord } from "@waypoint/web-core/types";

import { useToast } from "@/components/ui/Toast";
import { handleAuthFailure } from "@/lib/auth";

interface StarterSendOptions {
  host: string;
  token: string;
  sessionId: string;
  session: SessionRecord | null;
  catalog: BackendCatalog;
  onPending: OptimisticSends["add"];
}

// Sends a starter prompt as it is, once: its button goes with the empty thread, and a second tap before that is dropped.
export function useStarterSend({ host, token, sessionId, session, catalog, onPending }: StarterSendOptions): (text: string) => void {
  const { toast } = useToast();
  const inFlight = useRef(false);
  return useCallback(
    (text: string) => {
      if (inFlight.current) return;
      inFlight.current = true;
      const settle = onPending(text, []);
      void deliverInput({ host, token, sessionId, session, catalog, text, controlCommands: false })
        .then(() => settle(true))
        .catch((error: unknown) => {
          settle(false);
          if (isAuthError(error)) handleAuthFailure();
          else toast({ message: error instanceof Error ? error.message : "failed to send input", tone: "error" });
        })
        .finally(() => {
          inFlight.current = false;
        });
    },
    [host, token, sessionId, session, catalog, onPending, toast],
  );
}
