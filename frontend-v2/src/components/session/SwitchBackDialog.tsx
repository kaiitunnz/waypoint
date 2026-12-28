"use client";

import type { SwitchBackQuestion } from "@waypoint/web-core/session/modelFallback";

import { ConfirmDialog } from "@/components/ui/ConfirmDialog";

// What a switch back asks, held until it is answered.
export function SwitchBackDialog({ question, onAnswer }: { question: SwitchBackQuestion | null; onAnswer: (yes: boolean) => void }) {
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
