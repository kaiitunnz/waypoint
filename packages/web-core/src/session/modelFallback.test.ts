import { describe, expect, it } from "vitest";

import { buildCatalog } from "../backends";
import type { BackendDescriptor, BackendModelOption, SessionRecord } from "../types";
import { modelFallback, offersSwitchBack, switchBackQuestion } from "./modelFallback";

const MODELS: BackendModelOption[] = [
  { id: "opus", label: "Opus 5.6", equivalent_ids: ["claude-opus-5-6"] },
  { id: "claude-opus-5", label: "Opus 5" },
];

const session = (patch: Partial<SessionRecord> = {}) =>
  ({
    backend: "claude_code",
    transport: "claude_tty",
    status: "idle",
    model: "opus",
    fallback_model: "claude-opus-5",
    ...patch,
  }) as SessionRecord;

const catalogOf = (transport: Record<string, boolean>, settings: Record<string, boolean> = {}) =>
  buildCatalog([
    {
      id: "claude_code",
      transport_id: "claude_tty",
      supported_transports: ["claude_tty"],
      agent_capabilities: {},
      transport_capabilities: transport,
      capabilities: settings,
    } as unknown as BackendDescriptor,
  ]);

const restarting = catalogOf({ supports_set_model_with_restart: true });
const inline = catalogOf({ supports_set_model_inline: true }, { settings_change_interrupts_turn: true });

describe("modelFallback", () => {
  it("names the chosen and the running model", () => {
    expect(modelFallback(session(), restarting, MODELS)).toEqual({ chosen: "opus", chosenLabel: "Opus 5.6", runningLabel: "Opus 5" });
  });

  it("names a running model before the model list loads", () => {
    expect(modelFallback(session(), restarting, [])).toMatchObject({ chosenLabel: "opus", runningLabel: "Opus 5" });
  });

  it("is null while the chosen model runs", () => {
    expect(modelFallback(session({ fallback_model: null }), restarting, MODELS)).toBeNull();
    expect(modelFallback(null, restarting, MODELS)).toBeNull();
  });

  it("is null where no switch back can be offered", () => {
    expect(modelFallback(session({ status: "exited" }), restarting, MODELS)).toBeNull();
    expect(modelFallback(session(), catalogOf({}), MODELS)).toBeNull();
  });
});

describe("offersSwitchBack", () => {
  it("needs another model running, a live session and a way to set the model", () => {
    expect(offersSwitchBack(session(), restarting)).toBe(true);
    expect(offersSwitchBack(session(), inline)).toBe(true);
    expect(offersSwitchBack(session({ fallback_model: null }), restarting)).toBe(false);
    expect(offersSwitchBack(session({ status: "exited" }), restarting)).toBe(false);
    expect(offersSwitchBack(session(), catalogOf({}))).toBe(false);
    expect(offersSwitchBack(null, restarting)).toBe(false);
  });
});

describe("switchBackQuestion", () => {
  it("asks for the restart where the model changes by one, whatever the session is doing", () => {
    expect(switchBackQuestion(session(), restarting, "Claude Code", "Opus 5.6")).toEqual({
      title: "Switch back to Opus 5.6?",
      detail: "Restart Claude Code with Opus 5.6? The current turn is interrupted and the session resumes with the new settings.",
      confirmLabel: "Apply restart",
      restarts: true,
    });
  });

  it("asks before cutting off a turn where the model changes in place", () => {
    expect(switchBackQuestion(session({ status: "running" }), inline, "Claude Code", "Opus 5.6")).toMatchObject({
      title: "Interrupt the current turn?",
      restarts: false,
    });
    expect(switchBackQuestion(session(), inline, "Claude Code", "Opus 5.6")).toBeNull();
  });
});
