"use client";

import { useCallback, useState } from "react";

import type { BackendCatalog } from "@waypoint/web-core/backends";
import { useConfirmation } from "@waypoint/web-core/hooks/useConfirmation";
import { useSessionModels } from "@waypoint/web-core/hooks/useSessionModels";
import { useSessionTuning } from "@waypoint/web-core/hooks/useSessionTuning";
import { modelFallback, restartQuestion, switchBackQuestion } from "@waypoint/web-core/session/modelFallback";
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
  const [asking, setAsking] = useState(false);
  const { modelOptions } = useSessionModels(host, token, session, handleAuthFailure);
  const onError = useCallback(
    (message: string) => {
      if (message) toast({ message, tone: "error", key: "switch-back" });
    },
    [toast],
  );
  // Asked where the model could not be picked in place.
  const refused = useConfirmation();
  const { busy, switchBack } = useSessionTuning({
    host,
    token,
    session,
    catalog,
    onSession,
    onError,
    onAuthFailure: handleAuthFailure,
    confirmRestart: refused.ask,
  });
  const fallback = modelFallback(session, catalog, modelOptions);
  if (!fallback) return null;
  const question = switchBackQuestion(session, catalog, agentName, fallback.chosenLabel);
  const shown = asking ? question : refused.open ? restartQuestion(agentName, fallback.chosenLabel) : null;

  return (
    <>
      <Strip
        glyph={<Icon name="switch" size={16} />}
        label={`Running ${fallback.runningLabel}`}
        action={busy.model ? "Switching…" : "Switch back"}
        ariaLabel={`Running ${fallback.runningLabel}. Switch back to ${fallback.chosenLabel}`}
        disabled={busy.model}
        onToggle={question ? () => setAsking(true) : () => void switchBack()}
      />
      <ConfirmDialog
        open={shown !== null}
        title={shown?.title ?? ""}
        detail={shown?.detail ?? ""}
        confirmLabel={shown?.confirmLabel ?? ""}
        tone={shown?.restarts ? "primary" : "danger"}
        onConfirm={() => (asking ? void switchBack(true) : refused.answer(true))}
        onClose={() => {
          setAsking(false);
          refused.answer(false);
        }}
      />
    </>
  );
}
