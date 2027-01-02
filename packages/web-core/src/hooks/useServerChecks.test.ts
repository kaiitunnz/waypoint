import { afterEach, describe, expect, it, vi } from "vitest";

import { onTokenRefused } from "../api";
import { checkServer } from "./useServerChecks";

const server = { url: "http://100.84.3.19:8787", token: "t" };
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

function answers(...responses: (Response | Error)[]) {
  const fetch = vi.fn<(url: string) => Promise<Response>>(async () => {
    const next = responses.shift();
    if (!next || next instanceof Error) throw next ?? new Error("no more answers");
    return next;
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("asking a saved server", () => {
  it("finds it reachable, with what it says of itself", async () => {
    const info = { id: "b", name: "build-box", version: "1" };
    answers(json(info));

    expect(await checkServer(server, "http")).toEqual({ reach: "reachable", info });
  });

  it("asks an older server about the sign-in another way", async () => {
    const fetch = answers(json({}, 404), json({}));

    expect(await checkServer(server, "http")).toEqual({ reach: "reachable", info: null });
    expect(fetch.mock.calls[1][0]).toBe(`${server.url}/api/me`);
  });

  it("reports a refused sign-in, and counts the server as answering", async () => {
    const refused = vi.fn();
    const stop = onTokenRefused(refused);
    answers(json({ detail: "no" }, 401));

    expect((await checkServer(server, "http")).reach).toBe("reachable");
    expect(refused).toHaveBeenCalledWith("t", `${server.url}/api/server`);
    stop();
  });

  it("says a server that does not answer is unreachable, or that an https page cannot call it", async () => {
    answers(new TypeError("Failed to fetch"));
    expect((await checkServer(server, "http")).reach).toBe("unreachable");

    answers(new TypeError("Failed to fetch"));
    expect((await checkServer(server, "https")).reach).toBe("needs-https");
  });
});
