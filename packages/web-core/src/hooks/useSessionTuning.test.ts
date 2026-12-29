import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, fetchSession, setSessionModel } from "../api";
import type { SwitchBackQuestion } from "../session/modelFallback";
import { claudeTtyCatalog, switchedSession } from "../test-helpers";
import type { SessionRecord } from "../types";
import { useSessionTuning, type SessionTuningActions } from "./useSessionTuning";

vi.mock("../api", async (original) => ({
  ...(await original<typeof import("../api")>()),
  fetchSession: vi.fn(),
  setSessionModel: vi.fn(),
}));

const switched = switchedSession();

const keeping = claudeTtyCatalog({ supports_set_model_with_restart: true, supports_switch_back_in_place: true });
const restarting = claudeTtyCatalog({ supports_set_model_with_restart: true });
const interrupting = claudeTtyCatalog({ supports_set_model_with_restart: true }, { settings_change_interrupts_turn: true });

function tuningOf(
  catalog: ReturnType<typeof claudeTtyCatalog>,
  confirmRestart?: (question: SwitchBackQuestion) => boolean,
  { session = switched, confirmInterrupt }: { session?: SessionRecord; confirmInterrupt?: () => boolean } = {},
) {
  const onSession = vi.fn();
  const onError = vi.fn();
  let actions: SessionTuningActions | null = null;
  function Probe() {
    actions = useSessionTuning({
      host: "h",
      token: "t",
      session,
      catalog,
      modelOptions: [{ id: "opus", label: "Opus 5.6" }],
      onSession,
      onError,
      onAuthFailure: vi.fn(),
      confirmRestart,
      confirmInterrupt,
    });
    return null;
  }
  renderToStaticMarkup(createElement(Probe));
  return { actions: actions as unknown as SessionTuningActions, onSession, onError };
}

const request = vi.mocked(setSessionModel);
const read = vi.mocked(fetchSession);

beforeEach(() => {
  request.mockReset();
  request.mockResolvedValue(switched);
  read.mockReset();
  read.mockResolvedValue(switched);
});

describe("switchBack", () => {
  it("sends no restart where nothing was asked, as the strip does between turns", async () => {
    const { actions, onSession } = tuningOf(keeping);
    await actions.switchBack(false);
    expect(request.mock.calls).toEqual([["h", "t", "s1", "opus", { allowRestart: false }]]);
    expect(onSession).toHaveBeenCalledWith(switched);
  });

  it("allows the restart the person agreed to", async () => {
    const { actions } = tuningOf(keeping);
    await actions.switchBack(true);
    expect(request.mock.calls).toEqual([["h", "t", "s1", "opus", { allowRestart: true }]]);
  });

  it("asks when the backend refuses, and restarts only on yes", async () => {
    for (const yes of [true, false]) {
      request.mockReset();
      request.mockRejectedValueOnce(new ApiError("restart-required", 409)).mockResolvedValue(switched);
      const confirm = vi.fn(() => yes);
      const { actions, onSession, onError } = tuningOf(keeping, confirm);
      await actions.switchBack();
      expect(confirm).toHaveBeenCalledOnce();
      expect(request).toHaveBeenCalledTimes(yes ? 2 : 1);
      // The record read for the question, then the restarted one.
      expect(onSession).toHaveBeenCalledTimes(yes ? 2 : 1);
      expect(onError.mock.calls).toEqual([[""]]);
    }
  });

  it("asks about the session as it stands once refused, not as it was picked", async () => {
    request.mockRejectedValueOnce(new ApiError("restart-required", 409)).mockResolvedValue(switched);
    read.mockResolvedValue({ ...switched, status: "running" });
    const confirm = vi.fn(() => false);
    const { actions, onSession } = tuningOf(keeping, confirm);
    await actions.switchBack();
    expect(read).toHaveBeenCalledWith("h", "t", "s1");
    expect(onSession).toHaveBeenCalledWith({ ...switched, status: "running" });
    expect(confirm).toHaveBeenCalledWith(
      expect.objectContaining({
        detail:
          "Restart Claude Code with Opus 5.6? The current turn is interrupted, its background tasks end, and the session resumes with the new settings.",
      }),
    );
  });

  it("asks no second time about a restart already agreed to, on a backend without it", async () => {
    for (const agreed of [true, false]) {
      request.mockClear();
      const confirmInterrupt = vi.fn(() => false);
      const { actions } = tuningOf(interrupting, undefined, { session: { ...switched, status: "running" }, confirmInterrupt });
      await actions.switchBack(agreed);
      expect(confirmInterrupt).toHaveBeenCalledTimes(agreed ? 0 : 1);
      expect(request).toHaveBeenCalledTimes(agreed ? 1 : 0);
    }
  });

  it("sends a plain request to a backend without it", async () => {
    const { actions } = tuningOf(restarting);
    await actions.switchBack(true);
    expect(request.mock.calls).toEqual([["h", "t", "s1", "opus"]]);
  });
});
