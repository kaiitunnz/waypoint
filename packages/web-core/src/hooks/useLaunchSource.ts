"use client";

import { useEffect, useState } from "react";

import { fetchLaunchSettings, isAuthError } from "../api";
import { launchSourceView, sourceEnvEntries, type LaunchSourceRead, type LaunchSourceView } from "../launch/sessionSource";

export interface LaunchSourceState extends LaunchSourceView {
  retry: () => void;
}

// The variable rows of the session a launch starts from. The browser learns each key and
// never a value. `onAuthFailure` must be stable.
export function useLaunchSource(
  host: string,
  token: string,
  sessionId: string,
  enabled: boolean,
  onAuthFailure: () => void,
): LaunchSourceState {
  const [read, setRead] = useState<LaunchSourceRead>({ attempt: 0, entries: null, error: null });
  // A retry and a read enabled again each ask anew, so an earlier answer is never taken for theirs.
  const [run, setRun] = useState({ enabled, attempt: 0 });
  if (run.enabled !== enabled) setRun({ enabled, attempt: run.attempt + 1 });
  const { attempt } = run;

  useEffect(() => {
    if (!enabled) return;
    let current = true;
    fetchLaunchSettings(host, token, sessionId)
      .then((settings) => {
        if (current) setRead({ attempt, entries: sourceEnvEntries(settings), error: null });
      })
      .catch((error: unknown) => {
        if (!current) return;
        if (isAuthError(error)) onAuthFailure();
        else setRead({ attempt, entries: null, error: error instanceof Error ? error.message : "failed to load the session's settings" });
      });
    return () => {
      current = false;
    };
  }, [host, token, sessionId, enabled, attempt, onAuthFailure]);

  return { ...launchSourceView(read, attempt, enabled), retry: () => setRun((current) => ({ ...current, attempt: current.attempt + 1 })) };
}
