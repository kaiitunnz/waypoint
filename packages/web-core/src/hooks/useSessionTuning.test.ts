import { createElement, useState } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, fetchSession, setSessionModel } from "../api";
import { buildCatalog } from "../backends";
import type { BackendDescriptor, SessionRecord } from "../types";
import { useSessionTuning, type SessionTuningActions } from "./useSessionTuning";
import { useTuningDraft, type TuningDraftControls } from "./useTuningDraft";

vi.mock("../api", async (original) => ({
  ...(await original<typeof import("../api")>()),
  fetchSession: vi.fn(),
  setSessionModel: vi.fn(),
}));

const switched = {
  id: "s1",
  backend: "claude_code",
  transport: "claude_tty",
  status: "idle",
  model: "opus",
  fallback_model: "claude-opus-5",
} as SessionRecord;

const catalogOf = (transport: Record<string, boolean>) =>
  buildCatalog([
    {
      id: "claude_code",
      transport_id: "claude_tty",
      supported_transports: ["claude_tty"],
      agent_capabilities: {},
      transport_capabilities: transport,
      capabilities: {},
    } as unknown as BackendDescriptor,
  ]);

const keeping = catalogOf({ supports_set_model_with_restart: true, supports_switch_back_in_place: true });
const restarting = catalogOf({ supports_set_model_with_restart: true });

function tuningOf(catalog: ReturnType<typeof catalogOf>, confirmRestart?: (session: SessionRecord) => boolean) {
  const onSession = vi.fn();
  const onError = vi.fn();
  let actions: SessionTuningActions | null = null;
  function Probe() {
    actions = useSessionTuning({
      host: "h",
      token: "t",
      session: switched,
      catalog,
      onSession,
      onError,
      onAuthFailure: vi.fn(),
      confirmRestart,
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
      expect(onSession).toHaveBeenCalledTimes(yes ? 1 : 0);
      expect(onError.mock.calls).toEqual([[""]]);
    }
  });

  it("asks about the session as it stands once refused, not as it was picked", async () => {
    request.mockRejectedValueOnce(new ApiError("restart-required", 409)).mockResolvedValue(switched);
    read.mockResolvedValue({ ...switched, status: "running" });
    const confirm = vi.fn(() => false);
    const { actions } = tuningOf(keeping, confirm);
    await actions.switchBack();
    expect(read).toHaveBeenCalledWith("h", "t", "s1");
    expect(confirm).toHaveBeenCalledWith(expect.objectContaining({ status: "running" }));
  });

  it("sends today's request to a backend without it", async () => {
    const { actions } = tuningOf(restarting);
    await actions.switchBack(true);
    expect(request.mock.calls).toEqual([["h", "t", "s1", "opus"]]);
  });
});

describe("useTuningDraft", () => {
  const draftOf = (inPlace: boolean) => {
    const changes = { mode: vi.fn(), model: vi.fn(), effort: vi.fn() };
    const switchBack = vi.fn();
    let draft: TuningDraftControls | null = null;
    function Probe() {
      draft = useTuningDraft(
        {
          modeOptions: [],
          modelOptions: [],
          effortLevels: [],
          defaultModelId: null,
          defaultModelLabel: null,
          currentModel: "opus",
          fallbackModel: "claude-opus-5",
          switchBackInPlace: inPlace,
          currentEffort: null,
          permissionMode: null,
        },
        { mode: true, model: true, effort: true },
        changes,
        switchBack,
      );
      return null;
    }
    renderToStaticMarkup(createElement(Probe));
    return { draft: draft as unknown as TuningDraftControls, changes, switchBack };
  };

  it("switches back at once from the picker where the process can be kept", () => {
    const { draft, changes, switchBack } = draftOf(true);
    draft.select("model", "opus");
    expect(switchBack).toHaveBeenCalledOnce();
    expect(changes.model).not.toHaveBeenCalled();
  });

  it("stages it where it would restart", () => {
    const { draft, switchBack } = draftOf(false);
    draft.select("model", "opus");
    expect(switchBack).not.toHaveBeenCalled();
  });

  it("drops a staged switch back once the turn ends, so the next turn does not bring it back", () => {
    const switchBack = vi.fn();
    const changes = { mode: vi.fn(), model: vi.fn(), effort: vi.fn() };
    const seen: (string | null)[] = [];
    let step = 0;
    // Each step runs in a render, and its update renders the next.
    function Probe() {
      const [inPlace, setInPlace] = useState(false);
      const draft = useTuningDraft(
        {
          modeOptions: [],
          modelOptions: [],
          effortLevels: [],
          defaultModelId: null,
          defaultModelLabel: null,
          currentModel: "opus",
          fallbackModel: "claude-opus-5",
          switchBackInPlace: inPlace,
          currentEffort: null,
          permissionMode: null,
        },
        { mode: true, model: true, effort: true },
        changes,
        switchBack,
      );
      seen[step] = draft.pending.model;
      if (step === 0) draft.select("model", "opus"); // staged during a turn
      else if (step === 1) setInPlace(true); // the turn ends
      else if (step === 2) setInPlace(false); // the next turn starts
      step += 1;
      return null;
    }
    renderToStaticMarkup(createElement(Probe));
    expect(seen[1]).toBe("opus");
    expect(seen.at(-1)).toBeNull();
    expect(switchBack).not.toHaveBeenCalled();
  });
});
