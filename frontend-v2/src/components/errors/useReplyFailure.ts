"use client";

import { useCallback, useMemo } from "react";
import { useRouter } from "next/navigation";

import { isAuthError } from "@waypoint/web-core/api";
import { ConnectCancelled, errorSentence, refusalKind } from "@waypoint/web-core/errors";

import { useToast } from "@/components/ui/Toast";
import { handleAuthFailure } from "@/lib/auth";

import { useErrorDialogs } from "./ErrorDialogs";

const toastKey = (ask: string) => `reply:${ask}`;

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
  const { toast, dismiss } = useToast();
  const { refuse } = useErrorDialogs();
  const router = useRouter();
  const report = useCallback(
    (error: unknown, ask: string, { sessionId, retry, openTerminal, again }: ReplyFailureOptions) => {
      if (error instanceof ConnectCancelled) return;
      if (isAuthError(error)) return handleAuthFailure();
      const detail = errorSentence(error, "Couldn't send the reply");
      const kind = refusalKind(error);
      // A retry the server calls closed arrived the first time, and the card is on its way out.
      if (again && kind === "request-closed") return;
      if (!kind) {
        toast({ key: toastKey(ask), tone: "error", message: `${detail} Reply not sent.`, action: retry && { label: "Retry", onSelect: retry } });
        return;
      }
      const terminal = kind === "request-in-terminal";
      const action = openTerminal
        ? terminal || kind === "waiting-on-dialog"
          ? { label: "Open terminal", onSelect: openTerminal }
          : undefined
        : openTerminal === null
          ? undefined
          : { label: "Open session", onSelect: () => router.push(`/session/${sessionId}${terminal ? "?view=terminal" : ""}`) };
      refuse({ title: terminal ? "Answer it in the terminal" : "Reply not sent", detail, action });
    },
    [toast, refuse, router],
  );
  return useMemo(() => ({ report, dismiss: (ask: string) => dismiss(toastKey(ask)) }), [report, dismiss]);
}
