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
  // The Stop confirmation, owned by whatever stays mounted when a popover closes.
  confirming: boolean;
  askStop: () => void;
  cancelStop: () => void;
  stop: () => Promise<void>;
}

// Hold, release and stop a session's context watch. A failure is a toast; a
// success reads the session again, so the surface does not wait on the socket.
export function useWatchControls(
  session: SessionRecord | null,
  onSession: (session: SessionRecord) => void,
): WatchControlsApi {
  const { host, token } = useShellData();
  const reportFailure = useFailureToast();
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);

  async function run(call: (id: string) => Promise<void>, fallback: string) {
    if (busy || !session) return;
    setBusy(true);
    try {
      await call(session.id);
    } catch (error) {
      reportFailure(error, fallback);
      setBusy(false);
      return;
    }
    try {
      onSession(await fetchSession(host, token, session.id));
    } catch {
      // The change is made; the session's own socket carries it.
    } finally {
      setBusy(false);
    }
  }

  return {
    busy,
    hold: () => run((id) => setContextWatchPhase(host, token, id, "user-held"), "failed to hold the context watch"),
    release: () => run((id) => setContextWatchPhase(host, token, id, "normal"), "failed to release the context watch"),
    confirming,
    askStop: () => setConfirming(true),
    cancelStop: () => setConfirming(false),
    stop: () => run((id) => stopContextWatch(host, token, id), "failed to stop the context watch"),
  };
}
