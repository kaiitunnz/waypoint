"use client";

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef } from "react";

import { errorSentence, refusalKind } from "@waypoint/web-core/errors";

import { useErrorDialogs } from "@/components/errors/ErrorDialogs";
import type { Refusal } from "@/components/ui/ConfirmDialog";
import { useToast } from "@/components/ui/Toast";

export interface SendFailureNote {
  // Heads the dialog of a refusal.
  title: string;
  // What the notice of a failure says after the reason.
  after: string;
  retry?: () => void;
}

// How a message that did not go out is said: a dialog with the way out where it was refused, a notice with
// Retry where it failed. The notice goes once the person edits the box, sends again or leaves.
export function useSendNotices(sessionId: string, box: string, blockedWayOut: () => Refusal["action"]) {
  const { toast, dismiss } = useToast();
  const { refuse } = useErrorDialogs();
  const key = `send:${sessionId}`;
  // The box as the standing notice found it, unread until it has rendered.
  const found = useRef<{ box?: string } | null>(null);
  // What the session waits for may have come since the message was sent.
  const wayOut = useRef(blockedWayOut);
  useLayoutEffect(() => {
    wayOut.current = blockedWayOut;
  });

  const clear = useCallback(() => {
    found.current = null;
    dismiss(key);
  }, [dismiss, key]);

  useLayoutEffect(() => {
    const note = found.current;
    if (!note) return;
    if (note.box === undefined) note.box = box;
    else if (note.box !== box) clear();
  });
  useEffect(() => clear, [clear]);

  const failed = useCallback(
    (error: unknown, { title, after, retry }: SendFailureNote) => {
      const detail = errorSentence(error, "Couldn't send the message");
      const kind = refusalKind(error);
      if (kind) {
        refuse({ title, detail, action: kind === "waiting-on-dialog" ? wayOut.current() : undefined });
        return;
      }
      found.current = {};
      toast({ key, tone: "error", message: `${detail} ${after}`, action: retry && { label: "Retry", onSelect: retry } });
    },
    [toast, refuse, key],
  );

  return useMemo(() => ({ failed, clear }), [failed, clear]);
}
