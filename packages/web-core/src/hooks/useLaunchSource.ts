"use client";

import { useEffect, useState } from "react";

import { fetchLaunchSettings, isAuthError } from "../api";
import type { EnvEntry } from "../launch/env";
import { sourceEnvEntries } from "../launch/sessionSource";

export interface LaunchSourceState {
  // `idle` while the source cannot be used; the rows are known only when `ready`.
  status: "idle" | "loading" | "ready" | "error";
  entries: EnvEntry[];
  error: string | null;
  retry: () => void;
}

const NO_ENTRIES: EnvEntry[] = [];

// The variable rows of the session a launch starts from. The browser learns each key and
// never a value. `onAuthFailure` must be stable.
export function useLaunchSource(
  host: string,
  token: string,
  sessionId: string,
  enabled: boolean,
  onAuthFailure: () => void,
): LaunchSourceState {
  const [read, setRead] = useState<{ attempt: number; entries: EnvEntry[] | null; error: string | null }>({
    attempt: 0,
    entries: null,
    error: null,
  });
  const [attempt, setAttempt] = useState(0);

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

  const settled = enabled && read.attempt === attempt;
  const status = !enabled ? "idle" : settled && read.entries ? "ready" : settled && read.error ? "error" : "loading";
  return {
    status,
    entries: settled && read.entries ? read.entries : NO_ENTRIES,
    error: settled ? read.error : null,
    retry: () => setAttempt((value) => value + 1),
  };
}
