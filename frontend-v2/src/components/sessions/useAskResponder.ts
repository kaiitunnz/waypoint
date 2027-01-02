"use client";

import { useCallback, useId } from "react";

import { rowKey } from "@waypoint/web-core/merged";
import type { RetryOptions } from "@waypoint/web-core/pendingAskActions";

import { useErrorDialogs } from "@/components/errors/ErrorDialogs";
import { useReplyFailure } from "@/components/errors/useReplyFailure";
import { useShellData } from "@/lib/shell-data";
import { useLatestCallback } from "@/lib/useLatestCallback";

import { useAskLocks, useAskPhases } from "./AskLocks";

// `action` names which reply is in flight or went through.
export type AskPhase =
  | { state: "idle" }
  // `retrying`: the agent is not ready yet and the reply is being retried.
  | { state: "sending"; retrying: boolean; action?: string }
  | { state: "sent"; action?: string };

type Reply = (host: string, token: string, retry: RetryOptions) => Promise<void>;

// Runs one response to an ask. A failure leaves the card as it was, under a notice or a dialog.
// With a `lockId` under an AskLocksProvider, every surface of the ask shares the phase.
export function useAskResponder(lockId: string | undefined, sessionId: string, openTerminal?: (() => void) | null) {
  const { host, token, key: server } = useShellData();
  const own = useId();
  const shared = useAskLocks();
  const phases = useAskPhases();
  // Two servers can give their asks the same id.
  const [locks, id] = shared && lockId !== undefined ? [shared, rowKey(server, lockId)] : [phases, own];
  const { setPhase: setById } = locks;
  const setPhase = useCallback((next: AskPhase) => setById(id, next), [setById, id]);
  const phase = locks.phase(id);
  const { connected } = useErrorDialogs();
  const { report, dismiss: dismissNotice } = useReplyFailure();
  const key = lockId ?? own;
  // A notice's Retry may be used long after, so it reads the phase as it is then.
  const phaseNow = useLatestCallback(() => phase);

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
        const retry = () => {
          if (phaseNow().state === "idle") void attempt(run, action, true);
        };
        report(error, key, { sessionId, retry, openTerminal, again });
        return false;
      }
    },
    [host, token, key, sessionId, openTerminal, setPhase, connected, report, dismissNotice, phaseNow],
  );

  // A reply that has been edited since makes the failed one stale.
  const dismiss = useCallback(() => dismissNotice(key), [dismissNotice, key]);

  const busy = phase.state === "sending" || phase.state === "sent";
  return { phase, send, busy, dismiss };
}
