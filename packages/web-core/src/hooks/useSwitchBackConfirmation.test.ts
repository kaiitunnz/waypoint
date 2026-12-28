import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { restartQuestion } from "../session/modelFallback";
import { claudeTtyCatalog, switchedSession } from "../test-helpers";
import type { SessionRecord } from "../types";
import { useSwitchBackConfirmation } from "./useSwitchBackConfirmation";

// A server render runs no effects; the hook's are captured to run by hand.
const effects = vi.hoisted(() => [] as (() => void)[]);
vi.mock("react", async (original) => ({
  ...(await original<typeof import("react")>()),
  useEffect: (effect: () => void) => void effects.push(effect),
}));

const catalog = claudeTtyCatalog({ supports_set_model_with_restart: true });
const idleQuestion = restartQuestion(switchedSession(), catalog, "Opus 5.6");

// Asks the question of an idle session, then renders with the session as `now`.
function held(now: SessionRecord) {
  let confirmation: ReturnType<typeof useSwitchBackConfirmation> | null = null;
  let answered: Promise<boolean> | null = null;
  function Probe() {
    confirmation = useSwitchBackConfirmation(now, catalog);
    answered ??= confirmation.ask(idleQuestion);
    return null;
  }
  renderToStaticMarkup(createElement(Probe));
  for (const effect of effects) effect();
  return {
    ...(confirmation as unknown as ReturnType<typeof useSwitchBackConfirmation>),
    answered: answered as unknown as Promise<boolean>,
  };
}

beforeEach(() => {
  effects.length = 0;
});

describe("useSwitchBackConfirmation", () => {
  it("words an open question for the session as it is now", () => {
    expect(held(switchedSession({ status: "running" })).question?.detail).toBe(
      "Restart Claude Code with Opus 5.6? The current turn is interrupted, its background tasks end, and the session resumes with the new settings.",
    );
  });

  it("keeps it open while another model runs", async () => {
    const { answer, answered } = held(switchedSession());
    answer(true);
    await expect(answered).resolves.toBe(true);
  });

  it.each([
    ["runs its chosen model", { fallback_model: null }],
    ["has exited", { status: "exited" as const }],
  ])("declines it once the session %s", async (_, patch) => {
    const { answered } = held(switchedSession(patch));
    await expect(answered).resolves.toBe(false);
  });
});
