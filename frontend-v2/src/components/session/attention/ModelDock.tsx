"use client";

import { useCallback, useState } from "react";

import type { BackendCatalog } from "@waypoint/web-core/backends";
import { useSessionModels } from "@waypoint/web-core/hooks/useSessionModels";
import { useSessionTuning } from "@waypoint/web-core/hooks/useSessionTuning";
import { modelFallback, switchBackQuestion } from "@waypoint/web-core/session/modelFallback";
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

// The question a switch back asks is the strip's own, so the hook's is never put.
const confirmed = () => true;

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
  const { busy, changeModel } = useSessionTuning({
    host,
    token,
    session,
    catalog,
    onSession,
    onError,
    onAuthFailure: handleAuthFailure,
    confirmInterrupt: confirmed,
  });
  const fallback = modelFallback(session, modelOptions);
  if (!fallback) return null;
  const question = switchBackQuestion(session, catalog, agentName, fallback.chosenLabel);
  const switchBack = () => void changeModel(fallback.chosen, true);

  return (
    <>
      <Strip
        glyph={<Icon name="switch" size={16} />}
        label={`Running ${fallback.runningLabel}`}
        action={busy.model ? "Switching…" : "Switch back"}
        ariaLabel={`Running ${fallback.runningLabel}. Switch back to ${fallback.chosenLabel}`}
        disabled={busy.model}
        onToggle={question ? () => setAsking(true) : switchBack}
      />
      <ConfirmDialog
        open={asking && question !== null}
        title={question?.title ?? ""}
        detail={question?.detail ?? ""}
        confirmLabel={question?.confirmLabel ?? ""}
        tone={question?.restarts ? "primary" : "danger"}
        onConfirm={switchBack}
        onClose={() => setAsking(false)}
      />
    </>
  );
}
