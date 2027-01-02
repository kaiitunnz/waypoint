"use client";

import { useCallback, useMemo } from "react";

import { sessionHref, sessionTerminalHref } from "@waypoint/web-core/shellNav";

import { useToast } from "@/components/ui/Toast";
import { useServerRouter } from "@/lib/server-router";
import { useShellData } from "@/lib/shell-data";

import { useSayFailure } from "./useSayFailure";

// Two servers can hold asks of the same id.
const toastKey = (server: string, ask: string) => `reply:${server}:${ask}`;

export interface ReplyFailureOptions {
  sessionId: string;
  // Sends the reply again; left out where nothing is left to send it from.
  retry?: () => void;
  // Shows the session's terminal, on the session's own screen.
  openTerminal?: (() => void) | null;
  // The reply was sent again from a notice.
  again?: boolean;
}

// How a reply that did not go through is said: a dialog with the way out where it was refused, a
// notice with Retry where it failed.
export function useReplyFailure() {
  const { dismiss } = useToast();
  const sayFailure = useSayFailure();
  const router = useServerRouter();
  const { key: server, serverRef } = useShellData();
  const report = useCallback(
    (error: unknown, ask: string, { sessionId, retry, openTerminal, again }: ReplyFailureOptions) => {
      sayFailure(error, {
        fallback: "Couldn't send the reply",
        refused: (kind) => {
          // A retry the server calls closed arrived the first time, and the card is on its way out.
          if (again && kind === "request-closed") return null;
          const terminal = kind === "request-in-terminal";
          const action = openTerminal
            ? terminal || kind === "waiting-on-dialog"
              ? { label: "Open terminal", onSelect: openTerminal }
              : undefined
            : openTerminal === null
              ? undefined
              : { label: "Open session", onSelect: () => router.push(terminal ? sessionTerminalHref(sessionId, serverRef) : sessionHref(sessionId, serverRef)) };
          return { title: terminal ? "Answer it in the terminal" : "Reply not sent", action };
        },
        key: toastKey(server, ask),
        message: (detail) => `${detail} Reply not sent.`,
        retry,
      });
    },
    [sayFailure, router, server, serverRef],
  );
  return useMemo(() => ({ report, dismiss: (ask: string) => dismiss(toastKey(server, ask)) }), [report, dismiss, server]);
}
