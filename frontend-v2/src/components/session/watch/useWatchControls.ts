"use client";

import { useState } from "react";

import { fetchSession, setContextWatchPhase, stopContextWatch } from "@waypoint/web-core/api";
import type { SessionRecord } from "@waypoint/web-core/types";

import { useShellData } from "@/lib/shell-data";
import { useFailureToast } from "@/lib/useFailureToast";

export interface WatchControlsApi {
  // A call is in flight.
  busy: boolean;
  hold: () => Promise<void>;
  release: () => Promise<void>;
  // The Stop confirmation is open.
  confirming: boolean;
  askStop: () => void;
  cancelStop: () => void;
  stop: () => Promise<void>;
}

// A success reads the session again, so the surface does not wait on the socket.
export function useWatchControls(
  session: SessionRecord | null,
  onSession: (session: SessionRecord) => void,
): WatchControlsApi {
  const { host, token } = useShellData();
  const reportFailure = useFailureToast();
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);

  async function run(call: (id: string) => Promise<void>) {
    if (busy || !session) return;
    setBusy(true);
    try {
      await call(session.id);
    } catch (error) {
      setBusy(false);
      throw error;
    }
    try {
      onSession(await fetchSession(host, token, session.id));
    } catch {
      // The change is made; the session's own socket carries it.
    } finally {
      setBusy(false);
    }
  }

  const chip = (call: (id: string) => Promise<void>, fallback: string) => run(call).catch((error) => reportFailure(error, fallback));

  return {
    busy,
    hold: () => chip((id) => setContextWatchPhase(host, token, id, "user-held"), "failed to hold the context watch"),
    release: () => chip((id) => setContextWatchPhase(host, token, id, "normal"), "failed to release the context watch"),
    confirming,
    askStop: () => setConfirming(true),
    cancelStop: () => setConfirming(false),
    // Rejects with the failure, which the confirmation says itself.
    stop: () => run((id) => stopContextWatch(host, token, id)),
  };
}
