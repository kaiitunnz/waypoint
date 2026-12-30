"use client";

import { useState, type ReactNode } from "react";

import { lifecycleQuestion, type AssistantAction } from "@waypoint/web-core/assistant";

import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { useToast } from "@/components/ui/Toast";

import type { AssistantSide } from "./assistantSide";

// Clear context, Terminate and Reconnect, each asked first. Render `dialog` once.
export function useAssistantConfirm(assistant: AssistantSide | undefined): { ask: (action: AssistantAction) => void; dialog: ReactNode } {
  const { toast } = useToast();
  const [asking, setAsking] = useState<AssistantAction | null>(null);
  const run = async (action: AssistantAction) => {
    if (!assistant) return;
    const calls = { clear: assistant.reset, terminate: assistant.terminate, reconnect: assistant.reattach };
    try {
      await calls[action]();
    } catch (error) {
      toast({ message: error instanceof Error ? error.message : "failed to update the assistant", tone: "error" });
    }
  };
  const question = assistant && asking ? lifecycleQuestion(asking, assistant.supportsReattach) : null;
  return {
    ask: setAsking,
    dialog:
      question && asking ? (
        <ConfirmDialog
          open
          title={question.title}
          detail={question.detail}
          confirmLabel={question.confirmLabel}
          tone={question.tone}
          onConfirm={() => run(asking)}
          onClose={() => setAsking(null)}
        />
      ) : null,
  };
}
