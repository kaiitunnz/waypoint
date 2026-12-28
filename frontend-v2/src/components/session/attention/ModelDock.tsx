"use client";

import { useCallback } from "react";

import type { BackendCatalog } from "@waypoint/web-core/backends";
import { useConfirmation } from "@waypoint/web-core/hooks/useConfirmation";
import { useSessionModels } from "@waypoint/web-core/hooks/useSessionModels";
import { useSessionTuning } from "@waypoint/web-core/hooks/useSessionTuning";
import {
  modelFallback,
  restartQuestion,
  switchBackQuestion,
  type SwitchBackQuestion,
} from "@waypoint/web-core/session/modelFallback";
import type { SessionRecord } from "@waypoint/web-core/types";

import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { handleAuthFailure } from "@/lib/auth";
import { useShellData } from "@/lib/shell-data";

import { Strip } from "./Strip";

interface ModelDockProps {
  session: SessionRecord;
  catalog: BackendCatalog;
  agentName: string;
  onSession: (session: SessionRecord) => void;
}

// Says which model runs instead of the chosen one, and switches back.
export function ModelDock({ session, catalog, agentName, onSession }: ModelDockProps) {
  const { host, token } = useShellData();
  const { toast } = useToast();
  const { modelOptions } = useSessionModels(host, token, session, handleAuthFailure);
  const onError = useCallback(
    (message: string) => {
      if (message) toast({ message, tone: "error", key: "switch-back" });
    },
    [toast],
  );
  const fallback = modelFallback(session, catalog, modelOptions);
  const chosenLabel = fallback?.chosenLabel ?? "";
  // Asked before a switch back that restarts or cuts off a turn.
  const question = fallback ? switchBackQuestion(session, catalog, agentName, chosenLabel) : null;
  // The question before a switch back, or after one that could not be picked in place.
  const { question: asked, ask, answer } = useConfirmation<SwitchBackQuestion>();
  const confirmRestart = useCallback(
    (current: SessionRecord) => ask(restartQuestion(current, agentName, chosenLabel)),
    [ask, agentName, chosenLabel],
  );
  const { busy, switchBack } = useSessionTuning({
    host,
    token,
    session,
    catalog,
    onSession,
    onError,
    onAuthFailure: handleAuthFailure,
    confirmRestart,
  });
  if (!fallback) return null;
  const onSwitchBack = question
    ? () => void ask(question).then((yes) => (yes ? switchBack(true) : undefined))
    : () => void switchBack();

  return (
    <>
      <Strip
        glyph={<Icon name="switch" size={16} />}
        label={`Running ${fallback.runningLabel}`}
        action={busy.model ? "Switching…" : "Switch back"}
        ariaLabel={`Running ${fallback.runningLabel}. Switch back to ${fallback.chosenLabel}`}
        disabled={busy.model}
        onToggle={onSwitchBack}
      />
      <ConfirmDialog
        open={asked !== null}
        title={asked?.title ?? ""}
        detail={asked?.detail ?? ""}
        confirmLabel={asked?.confirmLabel ?? ""}
        tone={asked?.restarts ? "primary" : "danger"}
        onConfirm={() => answer(true)}
        onClose={() => answer(false)}
      />
    </>
  );
}
