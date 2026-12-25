// A session whose agent switched models by itself keeps the chosen one as its `model` and names the
// one running as its `fallback_model`. Picking the chosen model again switches back.

import type { BackendCatalog } from "../backends";
import { findModelOption } from "../launch/models";
import { formatResolvedModelLabel } from "../modelDisplay";
import type { BackendModelOption, SessionRecord } from "../types";

import { isExitedSession } from "./send";
import { changeInterruptsTurn, interruptPrompt, restartFields } from "./tuning";

export interface ModelFallback {
  // What a pick of the chosen model sends.
  chosen: string;
  // The chosen model in the name the app shows.
  chosenLabel: string;
  // The running model in the name the app shows.
  runningLabel: string;
}

// What the strip, the pickers and the settings forms show while another model runs; null where no
// switch back can be offered.
export function modelFallback(
  session: SessionRecord | null,
  catalog: BackendCatalog,
  modelOptions: readonly BackendModelOption[],
): ModelFallback | null {
  // A switch leaves a session with a chosen model, so the two come together.
  if (!session?.fallback_model || !session.model || !offersSwitchBack(session, catalog)) return null;
  return {
    chosen: session.model,
    chosenLabel: findModelOption(modelOptions, session.model)?.label ?? session.model,
    runningLabel: formatResolvedModelLabel(session.fallback_model, session.model, modelOptions) ?? session.fallback_model,
  };
}

// Whether the session can be switched back.
export function offersSwitchBack(session: SessionRecord | null, catalog: BackendCatalog): boolean {
  if (!session?.fallback_model || isExitedSession(session)) return false;
  const pair = catalog.capsFor(session.backend, session.transport);
  return Boolean(pair?.supports_set_model_inline || pair?.supports_set_model_with_restart);
}

export interface SwitchBackQuestion {
  title: string;
  detail: string;
  confirmLabel: string;
  // Whether it asks for a restart; otherwise it asks to cut off the running turn.
  restarts: boolean;
}

// What a switch back asks first, as a pick of a model does: the restart, or cutting off the
// running turn. Null where a pick applies at once.
export function switchBackQuestion(
  session: SessionRecord,
  catalog: BackendCatalog,
  agentName: string,
  chosenLabel: string,
): SwitchBackQuestion | null {
  if (restartFields(session, catalog).model) {
    return {
      title: `Switch back to ${chosenLabel}?`,
      detail: `Restart ${agentName} with ${chosenLabel}? The current turn is interrupted and the session resumes with the new settings.`,
      confirmLabel: "Apply restart",
      restarts: true,
    };
  }
  if (changeInterruptsTurn(session, catalog)) {
    return { title: "Interrupt the current turn?", detail: interruptPrompt("model"), confirmLabel: "Continue", restarts: false };
  }
  return null;
}
