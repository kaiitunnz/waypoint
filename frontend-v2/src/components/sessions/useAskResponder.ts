"use client";

import { useCallback, useEffect, useId, useRef } from "react";

import { refusalKind } from "@waypoint/web-core/errors";
import type { RetryOptions } from "@waypoint/web-core/pendingAskActions";

import { useErrorDialogs } from "@/components/errors/ErrorDialogs";
import { useReplyFailure } from "@/components/errors/useReplyFailure";
import { useShellData } from "@/lib/shell-data";
import { useMountedRef } from "@/lib/useMountedRef";

import { useAskLocks, useAskPhases } from "./AskLocks";

// `action` names which reply is in flight or went through.
export type AskPhase =
  | { state: "idle" }
  // `retrying`: the agent is not ready yet and the reply is being retried.
  | { state: "sending"; retrying: boolean; action?: string }
  | { state: "sent"; action?: string };

type Reply = (host: string, token: string, retry: RetryOptions) => Promise<void>;

// Runs one response to an ask. A failure leaves the card as it was and is said beside it.
// With a `lockId` under an AskLocksProvider, every surface of the ask shares the phase.
export function useAskResponder(lockId: string | undefined, sessionId: string, openTerminal?: (() => void) | null) {
  const { host, token } = useShellData();
  const own = useId();
  const shared = useAskLocks();
  const phases = useAskPhases();
  const [locks, id] = shared && lockId !== undefined ? [shared, lockId] : [phases, own];
  const { setPhase: setById } = locks;
  const setPhase = useCallback((next: AskPhase) => setById(id, next), [setById, id]);
  const phase = locks.phase(id);
  const { connected } = useErrorDialogs();
  const { report, dismiss: dismissNotice } = useReplyFailure();
  const key = lockId ?? own;
  const mounted = useMountedRef();
  // The phase as it is when a notice's Retry is used, which may be much later.
  const latest = useRef(phase);
  latest.current = phase;
  // This surface's notice goes with it: its Retry holds this surface's answer.
  const noticed = useRef(false);
  useEffect(
    () => () => {
      if (noticed.current) dismissNotice(key);
    },
    [dismissNotice, key],
  );

  const send = useCallback(
    async function attempt(run: Reply, action?: string, again = false): Promise<boolean> {
      dismissNotice(key);
      setPhase({ state: "sending", retrying: false, action });
      try {
        await connected(() => run(host, token, { onRetry: () => setPhase({ state: "sending", retrying: true, action }) }), { verb: "reply" });
        setPhase({ state: "sent", action });
        return true;
      } catch (error) {
        setPhase({ state: "idle" });
        // A retry the server calls closed arrived the first time, and the card is on its way out.
        if (again && refusalKind(error) === "request-closed") return false;
        const retry = mounted.current
          ? () => {
              if (latest.current.state === "idle") void attempt(run, action, true);
            }
          : undefined;
        noticed.current = retry !== undefined;
        report(error, key, { sessionId, retry, openTerminal });
        return false;
      }
    },
    [host, token, key, sessionId, openTerminal, setPhase, connected, report, dismissNotice, mounted],
  );

  // A reply that has been edited since makes the failed one stale.
  const dismiss = useCallback(() => dismissNotice(key), [dismissNotice, key]);

  const busy = phase.state === "sending" || phase.state === "sent";
  return { phase, send, busy, dismiss };
}
