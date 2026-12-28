import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, isRestartRequired, setSessionModel } from "./api";

afterEach(() => {
  vi.unstubAllGlobals();
});

const respond = (status: number, body: unknown) => {
  const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", fetch);
  return fetch;
};

describe("setSessionModel", () => {
  it("names allow_restart only when a restart is not allowed", async () => {
    for (const [options, body] of [
      [undefined, { model: "opus" }],
      [{ allowRestart: true }, { model: "opus" }],
      [{ allowRestart: false }, { model: "opus", allow_restart: false }],
    ] as const) {
      const fetch = respond(200, { session: {} });
      await setSessionModel("h", "t", "s1", "opus", options);
      expect(JSON.parse(fetch.mock.calls[0][1].body as string)).toEqual(body);
    }
  });

  it("tells a change that needs a restart from any other conflict", async () => {
    respond(409, { detail: "restart-required" });
    const refused = await setSessionModel("h", "t", "s1", "opus", { allowRestart: false }).catch((error) => error);
    expect(refused).toBeInstanceOf(ApiError);
    expect(isRestartRequired(refused)).toBe(true);
    expect(isRestartRequired(new ApiError("session is still being restored", 409))).toBe(false);
    expect(isRestartRequired(new Error("restart-required"))).toBe(false);
  });
});
