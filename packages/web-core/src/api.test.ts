import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, fetchAttachmentPreview, isRestartRequired, setSessionModel } from "./api";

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

describe("fetchAttachmentPreview", () => {
  it("asks for more than a report card gets only when told to", async () => {
    for (const [options, url] of [
      [undefined, "h/api/sessions/s1/attachments/a/preview"],
      [{ maxBytes: 200_000 }, "h/api/sessions/s1/attachments/a/preview?max_bytes=200000"],
    ] as const) {
      const fetch = respond(200, { content: "" });
      await fetchAttachmentPreview("h", "t", "s1", "a", options);
      expect(fetch.mock.calls[0][0]).toBe(url);
    }
  });
});
