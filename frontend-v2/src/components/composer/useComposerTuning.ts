"use client";

import { useCallback, useRef, useState } from "react";

import { permissionModesFor, type BackendCatalog } from "@waypoint/web-core/backends";
import { useConfirmation } from "@waypoint/web-core/hooks/useConfirmation";
import { useSessionModels } from "@waypoint/web-core/hooks/useSessionModels";
import { useSessionTuning } from "@waypoint/web-core/hooks/useSessionTuning";
import { useTuningDraft } from "@waypoint/web-core/hooks/useTuningDraft";
import {
  modelFallback,
  restartQuestion,
  switchBackRestartCost,
  switchesBackInPlace,
  type SwitchBackQuestion,
} from "@waypoint/web-core/session/modelFallback";
import {
  currentPicks,
  nextModeId,
  restartFields,
  tuningOptions,
  type TuningInput,
} from "@waypoint/web-core/session/tuning";
import type { SessionRecord } from "@waypoint/web-core/types";

import { handleAuthFailure } from "@/lib/auth";

interface Options {
  host: string;
  token: string;
  session: SessionRecord | null;
  catalog: BackendCatalog;
  agentName: string;
  onSession: (session: SessionRecord) => void;
  onError: (message: string) => void;
}

// The session's mode, model and effort as the composer changes them, and the
// state of the popover and the interrupt question.
export function useComposerTuning({ host, token, session, catalog, agentName, onSession, onError }: Options) {
  // Opened by Shift+Tab, the popover leaves the focus in the field, which keeps
  // cycling.
  const [openedBy, setOpenedBy] = useState<"trigger" | "key" | null>(null);
  // The setting waiting on a yes to cut off the running turn.
  const [interrupt, setInterrupt] = useState<{ field: string; answer: (yes: boolean) => void } | null>(null);
  const unanswered = useRef<((yes: boolean) => void) | null>(null);
  // The mode Shift+Tab last picked, in words for a screen reader.
  const [announcement, setAnnouncement] = useState("");
  const models = useSessionModels(host, token, session, handleAuthFailure);
  const confirmInterrupt = useCallback((field: string) => {
    // A newer question replaces an open one, which counts as declined.
    unanswered.current?.(false);
    return new Promise<boolean>((answer) => {
      unanswered.current = answer;
      setInterrupt({ field, answer });
    });
  }, []);
  const fallback = modelFallback(session, catalog, models.modelOptions);
  // The restart question after a switch back that could not be picked in place.
  const restartConfirm = useConfirmation<SwitchBackQuestion>(!session?.fallback_model);
  const { ask } = restartConfirm;
  const chosenLabel = fallback?.chosenLabel ?? "";
  const confirmRestart = useCallback(
    (current: SessionRecord) => ask(restartQuestion(current, agentName, chosenLabel)),
    [ask, agentName, chosenLabel],
  );
  const actions = useSessionTuning({
    host,
    token,
    session,
    catalog,
    onSession,
    onError,
    onAuthFailure: handleAuthFailure,
    confirmInterrupt,
    confirmRestart,
  });
  const input: TuningInput = {
    modeOptions: session ? permissionModesFor(session.backend, catalog) : [],
    modelOptions: models.modelOptions,
    effortLevels: models.effortLevels,
    defaultModelId: models.defaultModelId,
    defaultModelLabel: models.defaultModelLabel,
    currentModel: session?.model ?? null,
    fallbackModel: session?.fallback_model ?? null,
    switchBackInPlace: switchesBackInPlace(session, catalog),
    currentEffort: session?.effort ?? null,
    permissionMode: session?.permission_mode ?? null,
  };
  const restart = restartFields(session, catalog);
  const draft = useTuningDraft(
    input,
    restart,
    { mode: actions.changeMode, model: actions.changeModel, effort: actions.changeEffort },
    () => actions.switchBack(),
  );

  return {
    input,
    fallback,
    options: tuningOptions(input),
    draft,
    // What a restart to switch back does to the session now.
    switchBackCost: session ? switchBackRestartCost(session) : null,
    busy: actions.busy,
    defaultEffort: models.defaultEffort,
    open: openedBy !== null,
    takesFocus: openedBy !== "key",
    setOpen: (open: boolean) => setOpenedBy(open ? "trigger" : null),
    // False when the agent has no modes, so the key keeps its usual meaning.
    cycleMode: () => {
      if (input.modeOptions.length === 0) return false;
      const next = actions.busy.mode ? null : nextModeId(input.modeOptions, draft.shown.mode);
      if (next !== null) {
        draft.select("mode", next);
        if (restart.mode) setOpenedBy("key");
        const label = input.modeOptions.find((option) => option.id === next)?.label ?? next;
        const staged = restart.mode && next !== currentPicks(input).mode;
        setAnnouncement(staged ? `${label} mode, not applied until restart` : `${label} mode`);
      }
      return true;
    },
    announcement,
    restartConfirm,
    interrupt,
    dismissInterrupt: () => {
      interrupt?.answer(false);
      setInterrupt(null);
    },
  };
}

export type ComposerTuning = ReturnType<typeof useComposerTuning>;
