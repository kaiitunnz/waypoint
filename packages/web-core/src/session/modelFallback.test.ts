import { describe, expect, it, vi } from "vitest";

import { ApiError } from "../api";
import { claudeTtyCatalog as catalogOf, switchedSession as session } from "../test-helpers";
import type { BackendModelOption } from "../types";
import {
  confirmAsItStands,
  modelFallback,
  modelRestarts,
  offersInPlaceSwitchBack,
  offersSwitchBack,
  questionAsItStands,
  restartQuestion,
  sendSettingsModel,
  sendSwitchBack,
  settingsSwitchBack,
  stagedSwitchBackCost,
  switchBackQuestion,
  switchesBackInPlace,
} from "./modelFallback";

const MODELS: BackendModelOption[] = [
  { id: "opus", label: "Opus 5.6", equivalent_ids: ["claude-opus-5-6"] },
  { id: "claude-opus-5", label: "Opus 5" },
];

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
      expect(switchBackQuestion(session({ status }), restarting, "Opus 5.6")).toEqual({
        title: "Switch back to Opus 5.6?",
        detail: "Restart Claude Code with Opus 5.6? Its background tasks end, and the session resumes with the new settings.",
        confirmLabel: "Apply restart",
        restarts: true,
        chosenLabel: "Opus 5.6",
      });
    }
  });

  it("says during a turn that the turn is interrupted too", () => {
    for (const status of ["running", "waiting_input"] as const) {
      expect(switchBackQuestion(session({ status }), restarting, "Opus 5.6")?.detail).toBe(
        "Restart Claude Code with Opus 5.6? The current turn is interrupted, its background tasks end, and the session resumes with the new settings.",
      );
    }
  });

  it("asks before cutting off a turn where the model changes in place", () => {
    expect(switchBackQuestion(session({ status: "running" }), inline, "Opus 5.6")).toMatchObject({
      title: "Interrupt the current turn?",
      restarts: false,
    });
    expect(switchBackQuestion(session(), inline, "Opus 5.6")).toBeNull();
  });
});

describe("questionAsItStands", () => {
  it("words a restart question for a turn that started or ended under it", () => {
    const between = restartQuestion(session(), restarting, "Opus 5.6");
    const during = restartQuestion(session({ status: "running" }), restarting, "Opus 5.6");
    expect(questionAsItStands(between, session({ status: "running" }), restarting)).toEqual(during);
    expect(questionAsItStands(during, session(), restarting)).toEqual(between);
  });

  it("leaves the interrupt question and no question as they are", () => {
    const interrupt = switchBackQuestion(session({ status: "running" }), inline, "Opus 5.6");
    expect(questionAsItStands(interrupt, session(), inline)).toBe(interrupt);
    expect(questionAsItStands(null, session(), restarting)).toBeNull();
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
    expect(switchBackQuestion(session(), keeping, "Opus 5.6")).toBeNull();
    expect(switchBackQuestion(session({ status: "interrupted" }), keeping, "Opus 5.6")).toBeNull();
    expect(switchBackQuestion(session({ status: "running" }), keeping, "Opus 5.6")).toMatchObject({ restarts: true });
    // A backend without it still asks first.
    expect(switchBackQuestion(session(), restarting, "Opus 5.6")).toMatchObject({ restarts: true });
  });
});

describe("stagedSwitchBackCost", () => {
  const picks = { mode: null, model: "opus", effort: null };

  it("says what a staged switch back costs as the session is now", () => {
    expect(stagedSwitchBackCost(session(), picks)).toBe("Its background tasks end, and the session resumes with the new settings.");
    expect(stagedSwitchBackCost(session({ status: "running" }), picks)).toBe(
      "The current turn is interrupted, its background tasks end, and the session resumes with the new settings.",
    );
  });

  it("is null for a change of anything more, or one while the chosen model runs", () => {
    for (const other of [{ effort: "high" }, { mode: "plan" }, { model: "haiku" }, { model: null }]) {
      expect(stagedSwitchBackCost(session(), { ...picks, ...other })).toBeNull();
    }
    expect(stagedSwitchBackCost(session({ fallback_model: null }), picks)).toBeNull();
    expect(stagedSwitchBackCost(null, picks)).toBeNull();
  });
});

describe("confirmAsItStands", () => {
  it("asks about the session as the server has it, or as last known where it cannot be read", async () => {
    const known = session();
    const now = session({ status: "running" });
    const confirm = vi.fn(() => true);
    const publish = vi.fn();
    await expect(confirmAsItStands(() => Promise.resolve(now), publish, known, confirm)()).resolves.toBe(true);
    await expect(confirmAsItStands(() => Promise.reject(new Error("offline")), publish, known, confirm)()).resolves.toBe(true);
    expect(confirm.mock.calls).toEqual([[now], [known]]);
    expect(publish.mock.calls).toEqual([[now]]);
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

  it("restarts for a switch back a transport cannot make in place", () => {
    expect(settingsSwitchBack(session(), restarting, draft)).toBe("restart");
    expect(settingsSwitchBack(session(), restarting, { ...draft, restarting: true })).toBe("none");
  });

  it("is an ordinary change for another model, or where the model changes inline", () => {
    expect(settingsSwitchBack(session(), keeping, { ...draft, model: "haiku" })).toBe("none");
    expect(settingsSwitchBack(session(), keeping, { ...draft, switchBack: false })).toBe("none");
    expect(settingsSwitchBack(session(), inline, draft)).toBe("none");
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

  it("sends a plain request for another model, and nothing where a restart covers it", async () => {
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
