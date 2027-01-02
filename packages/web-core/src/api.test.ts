import { afterEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  connectSessionsSocket,
  connectTerminalSocket,
  deleteThread,
  fetchAttachmentPreview,
  forkSession,
  getForkOptions,
  isRestartRequired,
  onTokenRefused,
  runShell,
  sendInput,
  setSessionModel,
} from "./api";

afterEach(() => {
  vi.unstubAllGlobals();
});

const respond = (status: number, body: unknown) => {
  const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", fetch);
  return fetch;
};

describe("sendInput and runShell", () => {
  it("name the send, so a repeat of it is not sent again", async () => {
    let fetch = respond(200, {});
    await sendInput("h", "t", "s1", "hi", undefined, undefined, "m-1");
    expect(JSON.parse(fetch.mock.calls[0][1].body as string)).toEqual({ text: "hi", submit: true, client_id: "m-1" });
    fetch = respond(200, {});
    await runShell("h", "t", "s1", "date", "m-2");
    expect(JSON.parse(fetch.mock.calls[0][1].body as string)).toEqual({ command: "date", client_id: "m-2" });
  });
});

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

  it("carries what the server says can be done", async () => {
    respond(409, { detail: "ssh-master-required", code: "ssh-master-required", launch_target_id: "pw" });
    const failed = await deleteThread("h", "t", "codex", "a").catch((error) => error);
    expect([failed.code, failed.launchTargetId, failed.message]).toEqual(["ssh-master-required", "pw", "ssh-master-required"]);
  });

  it("takes a detail that is not words for none", async () => {
    respond(422, { detail: [{ loc: ["body"], msg: "field required" }] });
    const failed = await deleteThread("h", "t", "codex", "a").catch((error) => error);
    expect(failed.message).toBe("The server couldn't delete it. Try again.");
  });

  it("names no session where the server names none", async () => {
    respond(500, "Internal Server Error");
    const failed = await deleteThread("h", "t", "codex", "a").catch((error) => error);
    expect([failed.message, failed.sessionId]).toEqual(["The server couldn't delete it. Try again.", null]);
  });
});

describe("a socket the server closes", () => {
  const closeWith = (code: number) => {
    const sockets: { onclose?: (event: { code: number }) => void }[] = [];
    vi.stubGlobal(
      "WebSocket",
      class {
        onclose?: (event: { code: number }) => void;
        constructor() {
          sockets.push(this);
        }
      },
    );
    const refused: string[] = [];
    const stop = onTokenRefused((token, url) => refused.push(`${token} at ${url}`));
    connectSessionsSocket("http://h", "list", () => {});
    connectTerminalSocket("http://h", "terminal", "s1", { onChunk: () => {} });
    for (const socket of sockets) socket.onclose?.({ code });
    stop();
    return refused;
  };

  it("for its sign-in reports the token it was opened with, and the server's address", () => {
    expect(closeWith(4401)).toEqual(["list at http://h", "terminal at http://h"]);
  });

  it("for any other reason reports nothing", () => {
    expect(closeWith(1006)).toEqual([]);
  });
});
