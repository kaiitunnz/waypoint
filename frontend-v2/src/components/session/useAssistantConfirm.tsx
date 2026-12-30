"use client";

import { useState, type ReactNode } from "react";

import { lifecycleQuestion, type AssistantAction } from "@waypoint/web-core/assistant";
import { assistantOffers } from "@waypoint/web-core/session/inspectorActions";
import type { SessionRecord } from "@waypoint/web-core/types";

import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { useToast } from "@/components/ui/Toast";

import type { AssistantSide } from "./assistantSide";

// Clear context, Terminate and Reconnect, each asked first. Render `dialog` once.
export function useAssistantConfirm(
  assistant: AssistantSide | undefined,
  session: Pick<SessionRecord, "status"> | null,
  reconnect: () => Promise<unknown>,
): { ask: (action: AssistantAction) => void; dialog: ReactNode } {
  const { toast } = useToast();
  const [asking, setAsking] = useState<AssistantAction | null>(null);
  const run = async (action: AssistantAction) => {
    if (!assistant) return;
    const calls = { clear: assistant.reset, terminate: assistant.terminate, reconnect };
    try {
      await calls[action]();
    } catch (error) {
      toast({ message: error instanceof Error ? error.message : "failed to update the assistant", tone: "error" });
    }
  };
  // The session can change under an open question, from another window or device.
  const offered = Boolean(asking && assistant && session && assistantOffers(asking, session, assistant));
  if (asking && !offered) setAsking(null);
  const question = assistant && asking && offered ? lifecycleQuestion(asking, { supportsReattach: assistant.supportsReattach, filesWaiting: assistant.handoff.filesWaiting }) : null;
  return {
    ask: setAsking,
    dialog:
      question && asking ? (
        <ConfirmDialog open {...question} onConfirm={() => run(asking)} onClose={() => setAsking((current) => (current === asking ? null : current))} />
      ) : null,
  };
}
