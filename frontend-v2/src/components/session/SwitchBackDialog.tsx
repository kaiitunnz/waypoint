"use client";

import { useEffect, useRef, type RefObject } from "react";

import type { SwitchBackQuestion } from "@waypoint/web-core/session/modelFallback";

import { ConfirmDialog } from "@/components/ui/ConfirmDialog";

interface SwitchBackDialogProps {
  question: SwitchBackQuestion | null;
  onAnswer: (yes: boolean) => void;
  // The control the switch back came from, and whether the change under way disables it.
  opener: RefObject<HTMLElement | null>;
  busy: boolean;
}

export function SwitchBackDialog({ question, onAnswer, opener, busy }: SwitchBackDialogProps) {
  // The dialog cannot return the focus to an opener the pick has disabled, so it goes back once
  // the change is over.
  const asked = useRef(false);
  useEffect(() => {
    if (question) asked.current = true;
    if (question || busy || !asked.current) return;
    asked.current = false;
    // Only from around the opener (the page or its own dialog), so focus moved elsewhere stays.
    if (document.activeElement?.contains(opener.current)) opener.current?.focus({ preventScroll: true });
  }, [question, busy, opener]);

  return (
    <ConfirmDialog
      open={question !== null}
      title={question?.title ?? ""}
      detail={question?.detail ?? ""}
      confirmLabel={question?.confirmLabel ?? ""}
      tone={question?.restarts ? "primary" : "danger"}
      onConfirm={() => onAnswer(true)}
      onClose={() => onAnswer(false)}
    />
  );
}
