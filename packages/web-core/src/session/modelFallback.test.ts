import { describe, expect, it, vi } from "vitest";

import { ApiError } from "../api";
import { buildCatalog } from "../backends";
import type { BackendDescriptor, BackendModelOption, SessionRecord } from "../types";
import {
  confirmAsItStands,
  modelFallback,
  modelRestarts,
  offersInPlaceSwitchBack,
  offersSwitchBack,
  sendSettingsModel,
  sendSwitchBack,
  settingsRestartQuestion,
  settingsSwitchBack,
  stagedSwitchBackCost,
  switchBackQuestion,
  switchesBackInPlace,
} from "./modelFallback";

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
const keeping = catalogOf({ supports_set_model_with_restart: true, supports_switch_back_in_place: true });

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
  it("asks for the restart between turns, saying that background tasks end", () => {
    for (const status of ["idle", "interrupted"] as const) {
      expect(switchBackQuestion(session({ status }), restarting, "Claude Code", "Opus 5.6")).toEqual({
        title: "Switch back to Opus 5.6?",
        detail: "Restart Claude Code with Opus 5.6? Its background tasks end, and the session resumes with the new settings.",
        confirmLabel: "Apply restart",
        restarts: true,
      });
    }
  });

  it("says during a turn that the turn is interrupted too", () => {
    for (const status of ["running", "waiting_input"] as const) {
      expect(switchBackQuestion(session({ status }), restarting, "Claude Code", "Opus 5.6")?.detail).toBe(
        "Restart Claude Code with Opus 5.6? The current turn is interrupted, its background tasks end, and the session resumes with the new settings.",
      );
    }
  });

  it("asks before cutting off a turn where the model changes in place", () => {
    expect(switchBackQuestion(session({ status: "running" }), inline, "Claude Code", "Opus 5.6")).toMatchObject({
      title: "Interrupt the current turn?",
      restarts: false,
    });
    expect(switchBackQuestion(session(), inline, "Claude Code", "Opus 5.6")).toBeNull();
  });
});

describe("switching back in place", () => {
  it("is offered where the transport says so", () => {
    expect(offersInPlaceSwitchBack(session(), keeping)).toBe(true);
    expect(offersInPlaceSwitchBack(session(), restarting)).toBe(false);
    expect(offersInPlaceSwitchBack(null, keeping)).toBe(false);
  });

  it("keeps the process only between turns", () => {
    for (const status of ["idle", "interrupted"] as const) {
      expect(switchesBackInPlace(session({ status }), keeping)).toBe(true);
    }
    for (const status of ["running", "waiting_input", "starting", "error"] as const) {
      expect(switchesBackInPlace(session({ status }), keeping)).toBe(false);
    }
  });

  it("asks nothing between turns, and the restart question during one", () => {
    expect(switchBackQuestion(session(), keeping, "Claude Code", "Opus 5.6")).toBeNull();
    expect(switchBackQuestion(session({ status: "interrupted" }), keeping, "Claude Code", "Opus 5.6")).toBeNull();
    expect(switchBackQuestion(session({ status: "running" }), keeping, "Claude Code", "Opus 5.6")).toMatchObject({ restarts: true });
    // A backend without it still asks first.
    expect(switchBackQuestion(session(), restarting, "Claude Code", "Opus 5.6")).toMatchObject({ restarts: true });
  });
});

describe("stagedSwitchBackCost", () => {
  const picks = { mode: null, model: "opus", effort: null };
  const chosen = modelFallback(session(), restarting, MODELS)?.chosen;

  it("says what a staged switch back costs as the session is now", () => {
    expect(stagedSwitchBackCost(session(), picks, chosen)).toBe(
      "Its background tasks end, and the session resumes with the new settings.",
    );
    expect(stagedSwitchBackCost(session({ status: "running" }), picks, chosen)).toBe(
      "The current turn is interrupted, its background tasks end, and the session resumes with the new settings.",
    );
  });

  it("is null for a change of anything more, or one while the chosen model runs", () => {
    for (const other of [{ effort: "high" }, { mode: "plan" }, { model: "haiku" }, { model: null }]) {
      expect(stagedSwitchBackCost(session(), { ...picks, ...other }, chosen)).toBeNull();
    }
    expect(stagedSwitchBackCost(session(), picks, undefined)).toBeNull();
    expect(stagedSwitchBackCost(null, picks, chosen)).toBeNull();
  });
});

describe("settingsRestartQuestion", () => {
  const draft = { switchBack: true, model: "opus", modelChanged: true, apply: "restart" as const, restarts: 1 };
  const running = session({ status: "running" });

  it("asks the restart question where switching back is all that restarts", () => {
    expect(settingsRestartQuestion(running, keeping, draft, "Opus 5.6")).toBe(
      "Restart Claude Code with Opus 5.6? The current turn is interrupted, its background tasks end, and the session resumes with the new settings.",
    );
    // A backend without the in-place switch restarts between turns too.
    expect(settingsRestartQuestion(session(), restarting, { ...draft, apply: "none" }, "Opus 5.6")).toBe(
      "Restart Claude Code with Opus 5.6? Its background tasks end, and the session resumes with the new settings.",
    );
  });

  it("leaves every other apply its general warnings", () => {
    for (const other of [
      { apply: "in-place" as const, restarts: 0 },
      { apply: "covered" as const },
      { restarts: 2 },
      // An interface switch holds the model back and is the one restart.
      { modelChanged: false },
      { model: "haiku" },
      { switchBack: false },
    ]) {
      expect(settingsRestartQuestion(running, keeping, { ...draft, ...other }, "Opus 5.6")).toBeNull();
    }
    expect(settingsRestartQuestion(running, inline, { ...draft, apply: "none" }, "Opus 5.6")).toBeNull();
    expect(settingsRestartQuestion(null, keeping, draft, "Opus 5.6")).toBeNull();
  });
});

describe("confirmAsItStands", () => {
  it("asks about the session as the server has it, or as last known where it cannot be read", async () => {
    const known = session();
    const now = session({ status: "running" });
    const confirm = vi.fn(() => true);
    await expect(confirmAsItStands(() => Promise.resolve(now), known, confirm)()).resolves.toBe(true);
    await expect(confirmAsItStands(() => Promise.reject(new Error("offline")), known, confirm)()).resolves.toBe(true);
    expect(confirm.mock.calls).toEqual([[now], [known]]);
  });
});

describe("sendSwitchBack", () => {
  const record = session();
  const refusal = () => new ApiError("restart-required", 409);

  it("sends once where the backend switches back", async () => {
    const send = vi.fn().mockResolvedValue(record);
    const confirm = vi.fn(() => true);
    await expect(sendSwitchBack(send, false, confirm)).resolves.toBe(record);
    expect(send.mock.calls).toEqual([[false]]);
    expect(confirm).not.toHaveBeenCalled();
  });

  it("asks before it restarts for a refused switch back", async () => {
    const send = vi.fn().mockRejectedValueOnce(refusal()).mockResolvedValue(record);
    await expect(sendSwitchBack(send, false, async () => true)).resolves.toBe(record);
    expect(send.mock.calls).toEqual([[false], [true]]);
  });

  it("restarts nothing when the person declines, or cannot be asked", async () => {
    for (const confirm of [() => false, undefined]) {
      const send = vi.fn().mockRejectedValue(refusal());
      await expect(sendSwitchBack(send, false, confirm)).resolves.toBeNull();
      expect(send.mock.calls).toEqual([[false]]);
    }
  });

  it("passes on any other failure, another conflict included", async () => {
    const busy = new ApiError("session is still being restored", 409);
    const confirm = vi.fn(() => true);
    await expect(sendSwitchBack(vi.fn().mockRejectedValue(busy), false, confirm)).rejects.toBe(busy);
    await expect(sendSwitchBack(vi.fn().mockRejectedValue(refusal()), true, confirm)).rejects.toThrow("restart-required");
    expect(confirm).not.toHaveBeenCalled();
  });
});

describe("settingsSwitchBack", () => {
  const draft = { switchBack: true, model: "opus", restarting: false };

  it("keeps the process between turns and restarts during one", () => {
    expect(settingsSwitchBack(session(), keeping, draft)).toBe("in-place");
    expect(settingsSwitchBack(session({ status: "running" }), keeping, draft)).toBe("restart");
  });

  it("leaves another staged restart to switch back", () => {
    expect(settingsSwitchBack(session(), keeping, { ...draft, restarting: true })).toBe("covered");
  });

  it("is an ordinary change for another model, and without the transport's support", () => {
    expect(settingsSwitchBack(session(), keeping, { ...draft, model: "haiku" })).toBe("none");
    expect(settingsSwitchBack(session(), keeping, { ...draft, switchBack: false })).toBe("none");
    expect(settingsSwitchBack(session(), restarting, draft)).toBe("none");
    expect(settingsSwitchBack(null, keeping, draft)).toBe("none");
  });
});

describe("a settings apply's model change", () => {
  const record = session();
  const refusal = () => new ApiError("restart-required", 409);

  it("counts a restart unless it is made in place or by another change", () => {
    expect(modelRestarts(true, "none")).toBe(true);
    expect(modelRestarts(true, "restart")).toBe(true);
    expect(modelRestarts(true, "in-place")).toBe(false);
    expect(modelRestarts(true, "covered")).toBe(false);
    expect(modelRestarts(false, "none")).toBe(false);
  });

  it("sends today's request for another model, and nothing where a restart covers it", async () => {
    const send = vi.fn().mockResolvedValue(record);
    await expect(sendSettingsModel("none", send, undefined)).resolves.toEqual({ updated: record, declined: false });
    expect(send.mock.calls).toEqual([[]]);
    send.mockClear();
    await expect(sendSettingsModel("covered", send, undefined)).resolves.toEqual({ updated: null, declined: false });
    expect(send).not.toHaveBeenCalled();
  });

  it("asks before the restart a switch back turns out to need, and stays staged on no", async () => {
    for (const yes of [true, false]) {
      const send = vi.fn().mockRejectedValueOnce(refusal()).mockResolvedValue(record);
      const confirm = vi.fn(() => yes);
      await expect(sendSettingsModel("in-place", send, confirm)).resolves.toEqual(
        yes ? { updated: record, declined: false } : { updated: null, declined: true },
      );
      expect(confirm).toHaveBeenCalledOnce();
      expect(send.mock.calls).toEqual(yes ? [[{ allowRestart: false }], [{ allowRestart: true }]] : [[{ allowRestart: false }]]);
    }
  });

  it("allows the restart the form warned of", async () => {
    const send = vi.fn().mockResolvedValue(record);
    await sendSettingsModel("restart", send, undefined);
    expect(send.mock.calls).toEqual([[{ allowRestart: true }]]);
  });
});
