import { createElement, useState } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

import type { TuningInput } from "../session/tuning";
import { useTuningDraft, type TuningDraftControls } from "./useTuningDraft";

// A session that switched from the chosen Opus, on a transport that restarts for tuning.
const switchedInput = (switchBackInPlace: boolean): TuningInput => ({
  modeOptions: [],
  modelOptions: [],
  effortLevels: [],
  defaultModelId: null,
  defaultModelLabel: null,
  currentModel: "opus",
  fallbackModel: "claude-opus-5",
  switchBackInPlace,
  currentEffort: null,
  permissionMode: null,
});

const restart = { mode: true, model: true, effort: true };
const changes = () => ({ mode: vi.fn(), model: vi.fn(), effort: vi.fn() });

describe("useTuningDraft", () => {
  const draftOf = (inPlace: boolean) => {
    const applied = changes();
    const switchBack = vi.fn();
    let draft: TuningDraftControls | null = null;
    function Probe() {
      draft = useTuningDraft(switchedInput(inPlace), restart, applied, switchBack);
      return null;
    }
    renderToStaticMarkup(createElement(Probe));
    return { draft: draft as unknown as TuningDraftControls, changes: applied, switchBack };
  };

  it("switches back at once from the picker where the process can be kept", () => {
    const { draft, changes: applied, switchBack } = draftOf(true);
    draft.select("model", "opus");
    expect(switchBack).toHaveBeenCalledOnce();
    expect(applied.model).not.toHaveBeenCalled();
  });

  it("stages it where it would restart", () => {
    const { draft, switchBack } = draftOf(false);
    draft.select("model", "opus");
    expect(switchBack).not.toHaveBeenCalled();
  });

  it("drops a staged switch back once the turn ends, so the next turn does not bring it back", () => {
    const switchBack = vi.fn();
    const applied = changes();
    const seen: (string | null)[] = [];
    let step = 0;
    // Each step runs in a render, and its update renders the next.
    function Probe() {
      const [inPlace, setInPlace] = useState(false);
      const draft = useTuningDraft(switchedInput(inPlace), restart, applied, switchBack);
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
