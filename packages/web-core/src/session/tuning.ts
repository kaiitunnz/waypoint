import { type BackendCatalog } from "../backends";
import { defaultModelChoiceLabel, effortLevelsFor, modelChoices } from "../launch/models";
import { effortLabel } from "../modelDisplay";
import type { BackendModelOption, BackendPermissionMode, SessionRecord } from "../types";

export type TuningField = "mode" | "model" | "effort";

export interface TuningInput {
  modeOptions: readonly BackendPermissionMode[];
  modelOptions: readonly BackendModelOption[];
  effortLevels: readonly string[];
  defaultModelId: string | null;
  defaultModelLabel: string | null;
  currentModel: string | null;
  // The model the agent runs instead of `currentModel`, after switching by itself.
  fallbackModel: string | null;
  // A switch back now keeps the agent's process, so it applies at once.
  switchBackInPlace?: boolean;
  currentEffort: string | null;
  permissionMode: string | null;
}

export interface TuningOptions {
  // The model choices, led by the session's own model when the list lacks it.
  modelEntries: BackendModelOption[];
  effortOptions: string[];
  // The session's effort when the options lack it, offered beside them.
  customEffort: string | null;
  hasModelPicker: boolean;
  hasEffortPicker: boolean;
}

export function tuningOptions(input: TuningInput): TuningOptions {
  const { modelOptions, effortLevels, currentModel, currentEffort, defaultModelId } = input;
  const modelEntries = modelChoices(modelOptions, currentModel);
  const effortOptions = effortLevelsFor(modelOptions, effortLevels, currentModel, defaultModelId);
  return {
    modelEntries,
    effortOptions,
    customEffort: currentEffort && !effortOptions.includes(currentEffort) ? currentEffort : null,
    hasModelPicker: modelOptions.length > 0 || currentModel !== null,
    hasEffortPicker: effortOptions.length > 0 || currentEffort !== null,
  };
}

// The mode, model and effort in words.
export function tuningSummary(input: TuningInput, options: TuningOptions): string[] {
  const parts: string[] = [];
  if (input.modeOptions.length > 0) {
    const matched = input.modeOptions.find((option) => option.id === (input.permissionMode ?? "default"));
    parts.push(matched?.label ?? "Default");
  }
  if (options.hasModelPicker) {
    const matched = options.modelEntries.find((option) => option.id === (input.currentModel ?? ""));
    parts.push(
      matched?.label ??
        (input.currentModel || defaultModelChoiceLabel(input.defaultModelLabel)),
    );
  }
  if (options.hasEffortPicker) {
    parts.push(input.currentEffort ? effortLabel(input.currentEffort) : "Default");
  }
  return parts;
}

export function nextModeId(modeOptions: readonly BackendPermissionMode[], shown: string): string | null {
  if (modeOptions.length === 0) return null;
  const index = modeOptions.findIndex((option) => option.id === shown);
  return modeOptions[(index + 1) % modeOptions.length].id;
}

export type RestartFields = Record<TuningField, boolean>;

// Which changes the session applies by restarting: those are staged and applied
// together. Mode and model resolve against the (agent, transport) pair; effort
// is the agent descriptor's own flag.
export function restartFields(session: SessionRecord | null, catalog: BackendCatalog): RestartFields {
  const pair = session?.transport ? catalog.capsFor(session.backend, session.transport) : undefined;
  return {
    mode: Boolean(pair?.supports_set_permission_mode_with_restart),
    model: Boolean(pair?.supports_set_model_with_restart),
    effort: Boolean(session && catalog.byId(session.backend)?.capabilities.supports_set_effort_with_restart),
  };
}

// Whether a pick of `model` (null for the default) leaves the session as it is.
// While another model runs, a pick of the chosen one switches back.
export function modelPickIsNoop(session: SessionRecord, model: string | null): boolean {
  return model === (session.model ?? null) && !session.fallback_model;
}

// Whether a turn runs or waits on the person, which a restart would cut off.
export function isTurnInFlight(session: SessionRecord): boolean {
  return session.status === "running" || session.status === "waiting_input";
}

export function changeInterruptsTurn(session: SessionRecord, catalog: BackendCatalog): boolean {
  const interrupts = catalog.byId(session.backend)?.capabilities.settings_change_interrupts_turn;
  return Boolean(interrupts) && isTurnInFlight(session);
}

export function interruptPrompt(field: string): string {
  return `Changing the ${field} restarts this session and interrupts the current turn. Continue?`;
}

// Picks waiting for a restart; null where nothing is picked.
export interface StagedPicks {
  mode: string | null;
  model: string | null;
  effort: string | null;
}

export const NO_STAGED_PICKS: StagedPicks = { mode: null, model: null, effort: null };

export interface TuningDraft {
  // What each control shows: the staged pick, or the session's own value.
  shown: { mode: string; model: string; effort: string };
  // The staged picks that differ from the session's values.
  pending: StagedPicks;
  hasPending: boolean;
}

// The session's own values, as the controls show them.
export function currentPicks(input: TuningInput): Record<TuningField, string> {
  return {
    mode: input.permissionMode ?? "default",
    model: input.currentModel ?? "",
    effort: input.currentEffort ?? "",
  };
}

// Whether picking a field's own value is still a change: the chosen model while another one runs.
function repickApplies(input: TuningInput, field: TuningField): boolean {
  return field === "model" && input.fallbackModel !== null;
}

// Whether a pick of `value` switches back at once rather than waiting for a restart: the chosen
// model while another runs, where the process can be kept and nothing else waits to restart it.
export function switchesBackAtOnce(input: TuningInput, pending: StagedPicks, value: string): boolean {
  return (
    Boolean(input.switchBackInPlace) &&
    input.fallbackModel !== null &&
    value === currentPicks(input).model &&
    pending.mode === null &&
    pending.effort === null
  );
}

// The staged picks after picking `value` for a field the session applies by restarting.
export function stagePick(input: TuningInput, staged: StagedPicks, field: TuningField, value: string): StagedPicks {
  const unchanged = value === currentPicks(input)[field] && !repickApplies(input, field);
  return { ...staged, [field]: unchanged ? null : value };
}

export function tuningDraft(input: TuningInput, staged: StagedPicks, restart: RestartFields): TuningDraft {
  const current = currentPicks(input);
  const shown = { ...current };
  const pending: StagedPicks = { ...NO_STAGED_PICKS };
  for (const field of ["mode", "model", "effort"] as const) {
    // A staged pick is ignored once the transport applies inline (after an
    // interface switch).
    const pick = restart[field] ? staged[field] : null;
    if (pick === null) continue;
    shown[field] = pick;
    if (pick !== current[field] || repickApplies(input, field)) pending[field] = pick;
  }
  // A switch back staged during a turn needs no restart once it can be done in place.
  if (pending.model !== null && switchesBackAtOnce(input, pending, pending.model)) pending.model = null;
  return { shown, pending, hasPending: Object.values(pending).some((value) => value !== null) };
}

// "Plan mode and Opus 5.5": the staged changes, for the restart prompt.
export function pendingRestartLabel(
  draft: TuningDraft,
  modeOptions: readonly BackendPermissionMode[],
  modelEntries: readonly BackendModelOption[],
): string {
  const { mode, model, effort } = draft.pending;
  return [
    mode !== null && mode !== ""
      ? `${modeOptions.find((option) => option.id === mode)?.label ?? mode} mode`
      : null,
    model !== null
      ? model
        ? (modelEntries.find((option) => option.id === model)?.label ?? model)
        : "the default model"
      : null,
    effort !== null ? (effort ? `${effortLabel(effort)} effort` : "the default effort") : null,
  ]
    .filter(Boolean)
    .join(" and ");
}
