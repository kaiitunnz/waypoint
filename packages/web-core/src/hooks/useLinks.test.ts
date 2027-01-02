import { afterEach, describe, expect, it, vi } from "vitest";

import type { LinksResponse } from "../types";
import { readLinks } from "./useLinks";

const HOST = "http://100.101.12.7:8787";
const json = (body: unknown, status = 200) => () => new Response(JSON.stringify(body), { status });
const server = { id: "aaaaaaaa", name: "studio-mac" };
const link = { server_id: "bbbbbbbb", name: "build-box" };
const links = (...entries: object[]) => ({ server, links: entries }) as unknown as LinksResponse;

function network(routes: Record<string, () => Response>) {
  const calls: string[] = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    const request = `${init.method ?? "GET"} ${url}`;
    calls.push(request);
    const answer = routes[request];
    if (!answer) throw new TypeError("Failed to fetch");
    return answer();
  });
  return calls;
}

async function shown(): Promise<unknown[]> {
  const seen: unknown[] = [];
  await readLinks(HOST, "t", (next) => seen.push(next));
  return seen;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("reading the linked servers", () => {
  it("shows what is stored, then what the check settles", async () => {
    network({
      [`GET ${HOST}/api/links`]: json(links(link)),
      [`POST ${HOST}/api/links/check`]: json(links({ ...link, name: "build-box-2" })),
    });

    expect(await shown()).toEqual([links(link), links({ ...link, name: "build-box-2" })]);
  });

  it("keeps what it read when the check fails", async () => {
    network({ [`GET ${HOST}/api/links`]: json(links(link)) });

    expect(await shown()).toEqual([links(link)]);
  });

  it("checks nothing where there is no link", async () => {
    const calls = network({ [`GET ${HOST}/api/links`]: json(links()) });

    expect(await shown()).toEqual([links()]);
    expect(calls).toEqual([`GET ${HOST}/api/links`]);
  });

  it("says a server that knows no links", async () => {
    network({ [`GET ${HOST}/api/links`]: json({ detail: "Not Found" }, 404) });

    expect(await shown()).toEqual([null]);
  });

  it("fails when the links cannot be read", async () => {
    network({});

    await expect(shown()).rejects.toThrow();
  });
});
