import { describe, expect, it } from "vitest";

import { buildCatalog } from "../backends";
import type { BackendDescriptor, SessionRecord } from "../types";
import {
  changeInterruptsTurn,
  modelPickIsNoop,
  nextModeId,
  NO_STAGED_PICKS,
  pendingRestartLabel,
  restartFields,
  stagePick,
  switchesBackAtOnce,
  tuningDraft,
  tuningOptions,
  tuningSummary,
  type TuningInput,
} from "./tuning";

const MODES = [
  { id: "default", label: "Default" },
  { id: "plan", label: "Plan" },
];

const MODELS = [
  { id: "opus", label: "Opus", supported_efforts: ["low", "high"] },
  { id: "haiku", label: "Haiku", supported_efforts: [] },
  { id: "other", label: "Other", supported_efforts: null },
];

const input = (patch: Partial<TuningInput> = {}): TuningInput => ({
  modeOptions: MODES,
  modelOptions: MODELS,
  effortLevels: ["low", "medium", "high"],
  defaultModelId: "opus",
  defaultModelLabel: "Opus",
  currentModel: null,
  fallbackModel: null,
  currentEffort: null,
  permissionMode: null,
  ...patch,
});

describe("tuningOptions", () => {
  it("gates efforts by the selected or default model", () => {
    expect(tuningOptions(input()).effortOptions).toEqual(["low", "high"]);
    expect(tuningOptions(input({ currentModel: "haiku" })).effortOptions).toEqual([]);
    expect(tuningOptions(input({ currentModel: "other" })).effortOptions).toEqual(["low", "medium", "high"]);
  });

  it("falls back to every listed effort with no model to resolve", () => {
    expect(tuningOptions(input({ defaultModelId: null })).effortOptions).toEqual(["low", "high"]);
  });

  it("names a current effort the options lack", () => {
    expect(tuningOptions(input({ currentEffort: "high" })).customEffort).toBeNull();
    expect(tuningOptions(input({ currentEffort: "turbo" })).customEffort).toBe("turbo");
    expect(tuningOptions(input()).customEffort).toBeNull();
  });

  it("lists a model the catalogue lacks", () => {
    const options = tuningOptions(input({ currentModel: "claude-x" }));
    expect(options.modelEntries[0]).toMatchObject({ id: "claude-x", label: "Custom · claude-x" });
    expect(options.hasModelPicker).toBe(true);
  });

  it("keeps a picker for a set value without options", () => {
    const options = tuningOptions(input({ modelOptions: [], currentModel: null, currentEffort: "high" }));
    expect(options.hasModelPicker).toBe(false);
    expect(options.hasEffortPicker).toBe(true);
  });
});

describe("tuningSummary", () => {
  it("names mode, model and effort", () => {
    const value = input({ permissionMode: "plan", currentModel: "opus", currentEffort: "high" });
    expect(tuningSummary(value, tuningOptions(value))).toEqual(["Plan", "Opus", "High"]);
  });
  it("names the defaults", () => {
    const value = input();
    expect(tuningSummary(value, tuningOptions(value))).toEqual(["Default", "Default (Opus)", "Default"]);
  });
});

describe("a saved pick equivalent to a row", () => {
  it("keeps its own id, under the row's label and efforts", () => {
    const value = input({
      modelOptions: [
        { id: "opus", label: "Opus 5.6", supported_efforts: ["low", "high"], equivalent_ids: ["opus[1m]"] },
        { id: "sonnet", label: "Sonnet", supported_efforts: ["max"] },
      ],
      currentModel: "opus[1m]",
    });
    const options = tuningOptions(value);
    expect(options.modelEntries.map((option) => option.id)).toEqual(["opus[1m]", "sonnet"]);
    expect(options.effortOptions).toEqual(["low", "high"]);
    expect(tuningSummary(value, options)).toEqual(["Default", "Opus 5.6", "Default"]);
  });
});

describe("nextModeId", () => {
  it("wraps and starts over from an unknown mode", () => {
    expect(nextModeId(MODES, "default")).toBe("plan");
    expect(nextModeId(MODES, "plan")).toBe("default");
    expect(nextModeId(MODES, "zzz")).toBe("default");
    expect(nextModeId([], "default")).toBeNull();
  });
});

describe("tuningDraft", () => {
  const restart = { mode: true, model: true, effort: false };

  it("shows staged picks only where the change restarts", () => {
    const draft = tuningDraft(input(), { mode: "plan", model: null, effort: "high" }, restart);
    expect(draft.shown).toEqual({ mode: "plan", model: "", effort: "" });
    expect(draft.pending).toEqual({ mode: "plan", model: null, effort: null });
    expect(draft.hasPending).toBe(true);
  });

  it("has nothing pending when a pick matches the session", () => {
    const draft = tuningDraft(input({ permissionMode: "plan" }), { ...NO_STAGED_PICKS, mode: "plan" }, restart);
    expect(draft.hasPending).toBe(false);
  });

  it("stages a pick, and drops it when the session's own value is picked again", () => {
    const value = input({ currentModel: "opus" });
    const staged = stagePick(value, NO_STAGED_PICKS, "model", "haiku");
    expect(staged.model).toBe("haiku");
    expect(stagePick(value, staged, "model", "opus").model).toBeNull();
  });

  it("stages the chosen model again while another one runs", () => {
    const value = input({ currentModel: "opus", fallbackModel: "claude-opus-5", permissionMode: "plan" });
    const staged = stagePick(value, NO_STAGED_PICKS, "model", "opus");
    const draft = tuningDraft(value, staged, restart);
    expect(draft.pending).toEqual({ mode: null, model: "opus", effort: null });
    expect(draft.shown.model).toBe("opus");
    expect(stagePick(value, NO_STAGED_PICKS, "mode", "plan").mode).toBeNull();
    // The default model, chosen, switches back the same way.
    const unset = input({ fallbackModel: "claude-opus-5" });
    expect(tuningDraft(unset, stagePick(unset, NO_STAGED_PICKS, "model", ""), restart).hasPending).toBe(true);
    // Once the session is back on the chosen model, the pick is no change.
    expect(tuningDraft(input({ currentModel: "opus" }), staged, restart).hasPending).toBe(false);
  });

  it("applies a switch back at once where the process can be kept", () => {
    const value = input({ currentModel: "opus", fallbackModel: "claude-opus-5", switchBackInPlace: true });
    expect(switchesBackAtOnce(value, NO_STAGED_PICKS, "opus")).toBe(true);
    // Not at once with another pick staged, or where the process cannot be kept.
    expect(switchesBackAtOnce(value, { ...NO_STAGED_PICKS, effort: "high" }, "opus")).toBe(false);
    expect(switchesBackAtOnce(value, { ...NO_STAGED_PICKS, mode: "plan" }, "opus")).toBe(false);
    expect(switchesBackAtOnce({ ...value, switchBackInPlace: false }, NO_STAGED_PICKS, "opus")).toBe(false);
    expect(switchesBackAtOnce(value, NO_STAGED_PICKS, "haiku")).toBe(false);
  });

  it("drops a switch back staged during a turn once it needs no restart", () => {
    const staged = { ...NO_STAGED_PICKS, model: "opus" };
    const during = input({ currentModel: "opus", fallbackModel: "claude-opus-5" });
    expect(tuningDraft(during, staged, restart).hasPending).toBe(true);
    const after = tuningDraft({ ...during, switchBackInPlace: true }, staged, restart);
    expect(after.hasPending).toBe(false);
    expect(after.shown.model).toBe("opus");
  });

  it("labels the staged changes", () => {
    const value = input({ currentModel: "opus" });
    const options = tuningOptions(value);
    const draft = tuningDraft(value, { mode: "plan", model: "", effort: null }, restart);
    expect(pendingRestartLabel(draft, MODES, options.modelEntries)).toBe("Plan mode and the default model");
  });
});

const descriptor = (settings: Record<string, boolean>): BackendDescriptor =>
  ({
    id: "claude_code",
    transport_id: "claude_tty",
    supported_transports: ["claude_tty"],
    agent_capabilities: {},
    transport_capabilities: {
      supports_set_permission_mode_with_restart: true,
      supports_set_model_with_restart: false,
    },
    capabilities: settings,
  }) as unknown as BackendDescriptor;

const session = (patch: Partial<SessionRecord> = {}) =>
  ({ backend: "claude_code", transport: "claude_tty", status: "idle", ...patch }) as SessionRecord;

describe("catalogue flags", () => {
  const catalog = buildCatalog([descriptor({ supports_set_effort_with_restart: true, settings_change_interrupts_turn: true })]);

  it("reads restart flags from the pair and the agent", () => {
    expect(restartFields(session(), catalog)).toEqual({ mode: true, model: false, effort: true });
    expect(restartFields(null, catalog)).toEqual({ mode: false, model: false, effort: false });
  });

  it("asks before interrupting a running turn only", () => {
    expect(changeInterruptsTurn(session({ status: "running" }), catalog)).toBe(true);
    expect(changeInterruptsTurn(session({ status: "waiting_input" }), catalog)).toBe(true);
    expect(changeInterruptsTurn(session(), catalog)).toBe(false);
  });
});

describe("modelPickIsNoop", () => {
  it("leaves the chosen model alone while it runs", () => {
    expect(modelPickIsNoop(session({ model: "opus" }), "opus")).toBe(true);
    expect(modelPickIsNoop(session({ model: null }), null)).toBe(true);
    expect(modelPickIsNoop(session({ model: "opus" }), "sonnet")).toBe(false);
  });

  it("lets a pick of the chosen model through while another runs", () => {
    expect(modelPickIsNoop(session({ model: "opus", fallback_model: "claude-opus-5" }), "opus")).toBe(false);
    expect(modelPickIsNoop(session({ model: null, fallback_model: "claude-opus-5" }), null)).toBe(false);
  });
});
