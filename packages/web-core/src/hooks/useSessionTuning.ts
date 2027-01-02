"use client";

import { useCallback, useState } from "react";

import { fetchSession, isAuthError, setSessionEffort, setSessionModel, setSessionPermissionMode } from "../api";
import type { BackendCatalog } from "../backends";
import {
  confirmAsItStands,
  modelFallback,
  offersInPlaceSwitchBack,
  restartQuestion,
  sendSwitchBack,
  type SwitchBackQuestion,
} from "../session/modelFallback";
import { changeInterruptsTurn, modelPickIsNoop, type TuningField } from "../session/tuning";
import type { BackendModelOption, SessionRecord } from "../types";

const FIELD_NAMES: Record<TuningField, string> = { mode: "permission mode", model: "model", effort: "effort" };

// `onSession`, `onError`, `onAuthFailure`, `confirmInterrupt` and `confirmRestart` must be stable:
// the returned changes keep their identity until the session changes.
export interface SessionTuningOptions {
  host: string;
  token: string;
  session: SessionRecord | null;
  catalog: BackendCatalog;
  // Names the chosen model in the restart question.
  modelOptions: readonly BackendModelOption[];
  onSession: (session: SessionRecord) => void;
  // Called with "" as a change starts, to clear the last failure.
  onError: (message: string) => void;
  onAuthFailure?: () => void;
  // Without one, only a `confirmed` change may interrupt a turn.
  confirmInterrupt?: (field: string) => boolean | Promise<boolean>;
  // Asks the person the restart question when a switch back turns out to need a restart. Without
  // one, it is not restarted.
  confirmRestart?: (question: SwitchBackQuestion) => boolean | Promise<boolean>;
}

export interface SessionTuningActions {
  busy: Record<TuningField, boolean>;
  // `confirmed` skips the interrupt question.
  changeMode: (mode: string, confirmed?: boolean) => Promise<void>;
  changeModel: (model: string, confirmed?: boolean) => Promise<void>;
  changeEffort: (effort: string, confirmed?: boolean) => Promise<void>;
  // Picks the chosen model again while the agent runs another. `restartAgreed` says the person
  // already said yes to the restart or interrupt question.
  switchBack: (restartAgreed?: boolean) => Promise<void>;
}

export function useSessionTuning({
  host,
  token,
  session,
  catalog,
  modelOptions,
  onSession,
  onError,
  onAuthFailure,
  confirmInterrupt,
  confirmRestart,
}: SessionTuningOptions): SessionTuningActions {
  const [busy, setBusy] = useState<Record<TuningField, boolean>>({ mode: false, model: false, effort: false });

  const change = useCallback(
    async (
      field: TuningField,
      confirmed: boolean,
      current: SessionRecord,
      request: () => Promise<SessionRecord | null>,
      fallback: string,
    ) => {
      if (!confirmed && changeInterruptsTurn(current, catalog) && !(await confirmInterrupt?.(FIELD_NAMES[field]))) {
        return;
      }
      setBusy((value) => ({ ...value, [field]: true }));
      onError("");
      try {
        const updated = await request();
        if (updated) onSession(updated);
      } catch (error) {
        if (isAuthError(error)) {
          onAuthFailure?.();
          return;
        }
        onError(error instanceof Error ? error.message : fallback);
      } finally {
        setBusy((value) => ({ ...value, [field]: false }));
      }
    },
    [catalog, confirmInterrupt, onAuthFailure, onError, onSession],
  );

  const changeMode = useCallback(
    async (mode: string, confirmed = false) => {
      if (!session || mode === (session.permission_mode ?? "default")) return;
      await change(
        "mode",
        confirmed,
        session,
        () => setSessionPermissionMode(host, token, session.id, mode),
        "failed to update mode",
      );
    },
    [change, host, token, session],
  );

  const changeModel = useCallback(
    async (model: string, confirmed = false) => {
      const cleaned = model.trim() || null;
      if (!session || modelPickIsNoop(session, cleaned)) return;
      await change(
        "model",
        confirmed,
        session,
        () => setSessionModel(host, token, session.id, cleaned),
        "failed to update model",
      );
    },
    [change, host, token, session],
  );

  const changeEffort = useCallback(
    async (effort: string, confirmed = false) => {
      const cleaned = effort.trim() || null;
      if (!session || cleaned === (session.effort ?? null)) return;
      await change(
        "effort",
        confirmed,
        session,
        () => setSessionEffort(host, token, session.id, cleaned),
        "failed to update effort",
      );
    },
    [change, host, token, session],
  );

  const switchBack = useCallback(
    async (restartAgreed = false) => {
      if (!session?.fallback_model || !session.model) return;
      const chosen = session.model;
      if (!offersInPlaceSwitchBack(session, catalog)) {
        await changeModel(chosen, restartAgreed);
        return;
      }
      const chosenLabel = modelFallback(session, catalog, modelOptions)?.chosenLabel ?? chosen;
      await change(
        "model",
        true,
        session,
        () =>
          sendSwitchBack(
            (allowRestart) => setSessionModel(host, token, session.id, chosen, { allowRestart }),
            restartAgreed,
            confirmRestart &&
              confirmAsItStands(
                () => fetchSession(host, token, session.id),
                onSession,
                session,
                (current) => confirmRestart(restartQuestion(current, catalog, chosenLabel)),
              ),
          ),
        "failed to update model",
      );
    },
    [catalog, change, changeModel, confirmRestart, host, modelOptions, onSession, session, token],
  );

  return { busy, changeMode, changeModel, changeEffort, switchBack };
}
