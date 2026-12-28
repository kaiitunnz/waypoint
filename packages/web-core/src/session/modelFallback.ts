// A session whose agent switched models by itself keeps the chosen one as its `model` and names the
// one running as its `fallback_model`. Picking the chosen model again switches back, in the running
// process where the transport can.

import { isRestartRequired } from "../api";
import { humaniseBackend, type BackendCatalog } from "../backends";
import { findModelOption } from "../launch/models";
import { formatResolvedModelLabel } from "../modelDisplay";
import type { BackendModelOption, SessionRecord } from "../types";

import { isExitedSession } from "./send";
import { changeInterruptsTurn, interruptPrompt, isTurnInFlight, restartFields, type StagedPicks } from "./tuning";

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

// Whether the transport can switch back without restarting the agent. A switch back then asks for
// a restart only once the backend says it needs one.
export function offersInPlaceSwitchBack(session: SessionRecord | null, catalog: BackendCatalog): boolean {
  if (!session?.transport) return false;
  return Boolean(catalog.capsFor(session.backend, session.transport)?.supports_switch_back_in_place);
}

// Whether no turn is running: idle, or stopped by the human.
export function isBetweenTurns(session: SessionRecord): boolean {
  return session.status === "idle" || session.status === "interrupted";
}

// Whether a switch back now keeps the process, so nothing is asked.
export function switchesBackInPlace(session: SessionRecord | null, catalog: BackendCatalog): boolean {
  return session !== null && offersInPlaceSwitchBack(session, catalog) && isBetweenTurns(session);
}

// Sends a switch back that may restart only once the person agreed: refused for needing a restart,
// it asks and sends again. Null where they decline.
export async function sendSwitchBack(
  send: (allowRestart: boolean) => Promise<SessionRecord>,
  restartAgreed: boolean,
  confirmRestart: (() => boolean | Promise<boolean>) | undefined,
): Promise<SessionRecord | null> {
  try {
    return await send(restartAgreed);
  } catch (error) {
    if (restartAgreed || !isRestartRequired(error)) throw error;
    if (!(await confirmRestart?.())) return null;
    return send(true);
  }
}

// The restart confirmation for `sendSwitchBack`, put about the session as the server has it when
// asked: a turn can have started since the pick.
export function confirmAsItStands(
  read: () => Promise<SessionRecord>,
  known: SessionRecord,
  confirm: (session: SessionRecord) => boolean | Promise<boolean>,
): () => Promise<boolean> {
  return async () => confirm(await read().catch(() => known));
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

// How applying a settings draft switches back: "covered" where another restart in the same apply
// does it, "in-place" where the process can be kept now, "restart" where it restarts, and "none" for
// any other model change and where the transport cannot switch back in place.
export type SwitchBackApply = "none" | "covered" | "in-place" | "restart";

export function settingsSwitchBack(
  session: SessionRecord | null,
  catalog: BackendCatalog,
  // `switchBack`: the pick was made while another model runs. `restarting`: another staged change
  // restarts the session.
  draft: { switchBack: boolean; model: string | null; restarting: boolean },
): SwitchBackApply {
  if (!session || !draft.switchBack || draft.model !== (session.model ?? null)) return "none";
  if (!offersInPlaceSwitchBack(session, catalog)) return "none";
  if (draft.restarting) return "covered";
  return isBetweenTurns(session) ? "in-place" : "restart";
}

// Whether a settings apply's model change restarts the session by itself.
export function modelRestarts(modelChanged: boolean, apply: SwitchBackApply): boolean {
  return modelChanged && apply !== "in-place" && apply !== "covered";
}

// Sends a settings apply's model change, or nothing where another restart in the apply makes it.
// `declined` says the person said no to the restart a switch back needs.
export async function sendSettingsModel(
  apply: SwitchBackApply,
  send: (options?: { allowRestart: boolean }) => Promise<SessionRecord>,
  confirmRestart: (() => boolean | Promise<boolean>) | undefined,
): Promise<{ updated: SessionRecord | null; declined: boolean }> {
  if (apply === "covered") return { updated: null, declined: false };
  if (apply === "none") return { updated: await send(), declined: false };
  const updated = await sendSwitchBack((allowRestart) => send({ allowRestart }), apply === "restart", confirmRestart);
  return { updated, declined: updated === null };
}

// What a restart to switch back does to the session as it is now.
function switchBackRestartCost(session: SessionRecord): string {
  return isTurnInFlight(session)
    ? "The current turn is interrupted, its background tasks end, and the session resumes with the new settings."
    : "Its background tasks end, and the session resumes with the new settings.";
}

export function restartQuestion(session: SessionRecord, agentName: string, chosenLabel: string): SwitchBackQuestion {
  return {
    title: `Switch back to ${chosenLabel}?`,
    detail: `Restart ${agentName} with ${chosenLabel}? ${switchBackRestartCost(session)}`,
    confirmLabel: "Apply restart",
    restarts: true,
  };
}

// What applying staged picks costs where they only switch back; null for any other staged change.
// `chosen` is the chosen model while another runs, as `modelFallback` names it.
export function stagedSwitchBackCost(
  session: SessionRecord | null,
  pending: StagedPicks,
  chosen: string | undefined,
): string | null {
  if (!session || chosen === undefined || pending.model !== chosen || pending.mode !== null || pending.effort !== null) {
    return null;
  }
  return switchBackRestartCost(session);
}

// The restart question a settings form shows in place of its general restart warnings, where
// switching back is all that restarts the session; null otherwise.
export function settingsRestartQuestion(
  session: SessionRecord | null,
  catalog: BackendCatalog,
  // `switchBack`: the pick was made while another model runs. `restarts`: how many the apply makes.
  draft: { switchBack: boolean; model: string | null; modelChanged: boolean; apply: SwitchBackApply; restarts: number },
  chosenLabel: string,
): string | null {
  if (!session || !draft.switchBack || draft.model !== (session.model ?? null)) return null;
  // The one restart has to be the model's, on a transport that changes it by restarting.
  if (draft.restarts !== 1 || !modelRestarts(draft.modelChanged, draft.apply)) return null;
  if (!restartFields(session, catalog).model) return null;
  return restartQuestion(session, humaniseBackend(session.backend, catalog), chosenLabel).detail;
}

// What a switch back asks first, as a pick of a model does: the restart, or cutting off the
// running turn. Null where it applies at once.
export function switchBackQuestion(
  session: SessionRecord,
  catalog: BackendCatalog,
  agentName: string,
  chosenLabel: string,
): SwitchBackQuestion | null {
  if (switchesBackInPlace(session, catalog)) return null;
  if (restartFields(session, catalog).model) return restartQuestion(session, agentName, chosenLabel);
  if (changeInterruptsTurn(session, catalog)) {
    return { title: "Interrupt the current turn?", detail: interruptPrompt("model"), confirmLabel: "Continue", restarts: false };
  }
  return null;
}
