"use client";

import { useCallback, useRef } from "react";

import type { BackendCatalog } from "@waypoint/web-core/backends";
import { useSessionModels } from "@waypoint/web-core/hooks/useSessionModels";
import { useSessionTuning } from "@waypoint/web-core/hooks/useSessionTuning";
import { useSwitchBackConfirmation } from "@waypoint/web-core/hooks/useSwitchBackConfirmation";
import {
  modelFallback,
  switchBackQuestion,
} from "@waypoint/web-core/session/modelFallback";
import type { SessionRecord } from "@waypoint/web-core/types";

import { SwitchBackDialog } from "@/components/session/SwitchBackDialog";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { handleAuthFailure } from "@/lib/auth";
import { useShellData } from "@/lib/shell-data";

import { Strip } from "./Strip";

interface ModelDockProps {
  session: SessionRecord;
  catalog: BackendCatalog;
  onSession: (session: SessionRecord) => void;
}

// Says which model runs instead of the chosen one, and switches back.
export function ModelDock({ session, catalog, onSession }: ModelDockProps) {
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
  // Asked up front where a switch back restarts or cuts off a turn.
  const question = fallback ? switchBackQuestion(session, catalog, chosenLabel) : null;
  const { question: asked, ask, answer } = useSwitchBackConfirmation(session, catalog);
  const strip = useRef<HTMLButtonElement>(null);
  const { busy, switchBack } = useSessionTuning({
    host,
    token,
    session,
    catalog,
    modelOptions,
    onSession,
    onError,
    onAuthFailure: handleAuthFailure,
    confirmRestart: ask,
  });
  if (!fallback) return null;
  const onSwitchBack = question
    ? () => void ask(question).then((yes) => (yes ? switchBack(true) : undefined))
    : () => void switchBack();

  return (
    <>
      <Strip
        ref={strip}
        glyph={<Icon name="switch" size={16} />}
        label={`Running ${fallback.runningLabel}`}
        action={busy.model ? "Switching…" : "Switch back"}
        ariaLabel={`Running ${fallback.runningLabel}. Switch back to ${fallback.chosenLabel}`}
        disabled={busy.model}
        onToggle={onSwitchBack}
      />
      <SwitchBackDialog question={asked} onAnswer={answer} opener={strip} busy={busy.model} />
    </>
  );
}
