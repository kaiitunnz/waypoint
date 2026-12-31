import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, deleteThread, fetchAttachmentPreview, forkSession, getForkOptions, isRestartRequired, requestErrorMessage, setSessionModel } from "./api";

afterEach(() => {
  vi.unstubAllGlobals();
});

const respond = (status: number, body: unknown) => {
  const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", fetch);
  return fetch;
};

describe("forkSession", () => {
  it("sends where the fork starts and ends, and nothing for a fork of everything", async () => {
    for (const points of [
      { start: { kind: "message", sequence: 4 }, end: { kind: "before", sequence: 9 } },
      { start: { kind: "nothing" } },
      undefined,
    ] as const) {
      const fetch = respond(200, { session: { id: "f" } });
      await forkSession("h", "t", "s1", points);
      expect(fetch.mock.calls[0][0]).toBe("h/api/sessions/s1/fork");
      const body = fetch.mock.calls[0][1].body as string | undefined;
      expect(body === undefined ? body : JSON.parse(body)).toEqual(points);
    }
  });
});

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

describe("getForkOptions", () => {
  it("offers nothing that needs fork points to a server without the route", async () => {
    respond(404, { detail: "Not Found" });
    expect(await getForkOptions("h", "t", "s1")).toEqual({ messages: null, compaction: null, summary: null, whole_only: true });
  });

  it("fails for a session the server does not have", async () => {
    respond(404, { detail: "session not found" });
    await expect(getForkOptions("h", "t", "s1")).rejects.toBeInstanceOf(ApiError);
  });
});

describe("deleteThread", () => {
  it("carries the session in the way beside the server's sentence", async () => {
    respond(409, { detail: "The session “X” still needs it.", session_id: "s1" });
    const refused = await deleteThread("h", "t", "codex", "a").catch((error) => error);
    expect(refused).toBeInstanceOf(ApiError);
    expect([refused.message, refused.status, refused.sessionId]).toEqual(["The session “X” still needs it.", 409, "s1"]);
  });

  it("names no session where the server names none", async () => {
    respond(500, "Internal Server Error");
    const failed = await deleteThread("h", "t", "codex", "a").catch((error) => error);
    expect([failed.message, failed.sessionId]).toEqual(["The server couldn't delete it. Try again.", null]);
  });
});

describe("requestErrorMessage", () => {
  it("words a request that never reached the server plainly, not as the browser does", () => {
    for (const browserText of ["Load failed", "Failed to fetch", "NetworkError when attempting to fetch resource."]) {
      expect(requestErrorMessage(new TypeError(browserText), "failed to load settings")).toBe("Can't reach the server. Check the connection and try again.");
    }
  });

  it("keeps the text of a failure the server answered", () => {
    expect(requestErrorMessage(new Error("session not found"), "failed to load settings")).toBe("session not found");
  });

  it("falls back for anything that is not an error with a message", () => {
    expect(requestErrorMessage("nope", "failed to load settings")).toBe("failed to load settings");
    expect(requestErrorMessage(new Error(""), "failed to apply settings")).toBe("failed to apply settings");
  });
});
