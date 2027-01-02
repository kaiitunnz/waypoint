import { afterEach, describe, expect, it, vi } from "vitest";

import { onTokenRefused } from "./api";
import { editServer, type ServerChange } from "./serverEdit";
import { createServerStore } from "./servers";
import { MemoryStorage } from "./test-helpers";
import type { ServerInfo } from "./types";

// studio-mac is on screen, build-box and gpu-rig are saved; NEW is where one of them goes.
const STUDIO = "http://100.101.12.7:8787";
const BUILD = "http://100.84.3.19:8787";
const RIG = "http://100.77.40.2:8787";
const NEW = "http://100.84.3.40:8787";
const info = (id: string, name: string): ServerInfo => ({ id, name, version: "1" });
const json = (body: unknown, status = 200) => () => new Response(JSON.stringify(body), { status });
const health = (id?: string) => json(id ? { status: "ok", server_id: id } : { status: "ok" });

interface Call {
  request: string;
  bearer: string | null;
}

// What answers at each `METHOD url`; anything else is not answered.
function network(routes: Record<string, () => Response>) {
  const calls: Call[] = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    const request = `${init.method ?? "GET"} ${url}`;
    calls.push({ request, bearer: new Headers(init.headers).get("Authorization") });
    const answer = routes[request];
    if (!answer) throw new TypeError("Failed to fetch");
    return answer();
  });
  return calls;
}

function device({ old = false } = {}) {
  const local = new MemoryStorage();
  const session = new MemoryStorage();
  let made = 0;
  const quiet = {
    single: { host: () => "", token: () => "", write: () => {}, clearToken: () => {} },
    recents: () => [],
    remember: () => {},
    unremember: () => {},
  };
  const store = createServerStore({
    local: () => local,
    session: () => session,
    newKey: () => `k${(made += 1)}`,
    forget: () => {},
    ...quiet,
  });
  const build = store.signedIn({ url: BUILD, token: "tb", info: old ? null : info("b", "build-box"), name: "build-box" });
  store.signedIn({ url: RIG, token: "tr", info: info("r", "gpu-rig"), name: "" });
  const studio = store.signedIn({ url: STUDIO, token: "ts", info: info("s", "studio-mac"), name: "" });
  const saved = (key: string) => store.getSnapshot().servers.find((server) => server.key === key);
  const edit = (key: string, change: Partial<ServerChange>, left = new AbortController().signal, on = store) =>
    editServer(key, { url: "", name: "", password: "", ...change }, left, on);
  // Another tab of the same device, on the same server.
  const otherTab = () => {
    const other = createServerStore({ local: () => local, session: () => new MemoryStorage(), forget: () => {}, ...quiet });
    other.getSnapshot();
    return other;
  };
  return { store, build, studio, saved, edit, otherTab };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("a server's new address", () => {
  it("asks nothing of a form saved as it was", async () => {
    const calls = network({});
    const { build, edit } = device();

    expect(await edit(build.key, {})).toEqual({ kind: "saved" });
    expect(calls).toEqual([]);
  });

  it("takes the address, with the saved sign-in sent only once its id has answered", async () => {
    const calls = network({ [`GET ${NEW}/health`]: health("b"), [`GET ${NEW}/api/server`]: json(info("b", "build-box")) });
    const { build, edit, saved } = device();

    expect(await edit(build.key, { url: NEW })).toEqual({ kind: "saved" });
    expect(saved(build.key)).toMatchObject({ url: NEW, token: "tb" });
    expect(calls).toEqual([
      { request: `GET ${NEW}/health`, bearer: null },
      { request: `GET ${NEW}/api/server`, bearer: "Bearer tb" },
    ]);
  });

  it.each([
    ["a saved server", "r", "gpu-rig"],
    ["a server not saved", "z", null],
  ])("sends nothing to an address where %s answers", async (_which, id, name) => {
    const calls = network({ [`GET ${NEW}/health`]: health(id) });
    const { build, edit, saved } = device();

    expect(await edit(build.key, { url: NEW, password: "pw" })).toEqual({ kind: "other-server", name });
    expect(saved(build.key)?.url).toBe(BUILD);
    expect(calls).toEqual([{ request: `GET ${NEW}/health`, bearer: null }]);
  });

  it("names the saved server answering where an older entry was sent", async () => {
    network({ [`GET ${NEW}/health`]: health("r") });
    const { build, edit } = device({ old: true });

    expect(await edit(build.key, { url: NEW })).toEqual({ kind: "other-server", name: "gpu-rig" });
  });

  it.each([
    ["an address that says no id, as an older server does", false, undefined],
    ["an entry that has no id to match", true, "z"],
  ])("asks the password for %s", async (_which, old, id) => {
    const calls = network({ [`GET ${NEW}/health`]: health(id) });
    const { build, edit, saved } = device({ old });

    expect(await edit(build.key, { url: NEW })).toEqual({ kind: "password" });
    expect(saved(build.key)?.url).toBe(BUILD);
    expect(calls).toEqual([{ request: `GET ${NEW}/health`, bearer: null }]);
  });

  it("asks the password where the saved sign-in is refused, and reports no refusal", async () => {
    network({ [`GET ${NEW}/health`]: health("b"), [`GET ${NEW}/api/server`]: json({ detail: "no" }, 401) });
    const refused = vi.fn();
    const stop = onTokenRefused(refused);
    const { build, edit, saved } = device();

    expect(await edit(build.key, { url: NEW })).toEqual({ kind: "password" });
    expect(saved(build.key)).toMatchObject({ url: BUILD, token: "tb" });
    expect(refused).not.toHaveBeenCalled();
    stop();
  });

  it.each([
    ["the address check is refused", {}],
    ["the address answers its id and then no sign-in check", { [`GET ${NEW}/health`]: health("b") }],
    ["the sign-in check fails", { [`GET ${NEW}/health`]: health("b"), [`GET ${NEW}/api/server`]: json({ detail: "no" }, 502) }],
  ])("reads the address as unreachable where %s", async (_which, routes) => {
    network({ [`GET ${NEW}/health`]: json({ detail: "no" }, 401), ...routes });
    const { build, edit, saved } = device();

    expect(await edit(build.key, { url: NEW })).toEqual({ kind: "unreachable", moving: true });
    expect(saved(build.key)?.url).toBe(BUILD);
  });

  it("takes the address with the server's password there, and the new sign-in", async () => {
    network({ [`GET ${NEW}/health`]: health("b"), [`POST ${NEW}/api/auth/login`]: json({ token: "new" }) });
    const { build, edit, saved } = device();

    expect(await edit(build.key, { url: NEW, password: "pw" })).toEqual({ kind: "saved" });
    expect(saved(build.key)).toMatchObject({ url: NEW, token: "new" });
  });

  it("takes an older server's address on the person's word, with the name kept on the device", async () => {
    const calls = network({ [`GET ${NEW}/health`]: health(), [`POST ${NEW}/api/auth/login`]: json({ token: "new" }) });
    const { build, edit, saved } = device({ old: true });

    expect(await edit(build.key, { url: NEW, name: "desk", password: "pw" })).toEqual({ kind: "saved" });
    expect(saved(build.key)).toMatchObject({ url: NEW, token: "new", name: "desk" });
    expect(calls.map((call) => call.request)).toEqual([`GET ${NEW}/health`, `POST ${NEW}/api/auth/login`]);
  });

  it("saves nothing of a refused password", async () => {
    network({ [`GET ${NEW}/health`]: health("b"), [`POST ${NEW}/api/auth/login`]: json({ detail: "invalid password" }, 401) });
    const { build, edit, saved } = device();

    expect(await edit(build.key, { url: NEW, password: "no" })).toMatchObject({ kind: "failed", field: "password" });
    expect(saved(build.key)?.url).toBe(BUILD);
  });

  it("ends a sign-in made after the person left, and saves nothing", async () => {
    const left = new AbortController();
    const calls = network({
      [`GET ${NEW}/health`]: health("b"),
      [`POST ${NEW}/api/auth/login`]: () => {
        left.abort();
        return new Response(JSON.stringify({ token: "new" }));
      },
      [`POST ${NEW}/api/auth/logout`]: () => new Response(null, { status: 204 }),
    });
    const { build, edit, saved } = device();

    expect(await edit(build.key, { url: NEW, password: "pw" }, left.signal)).toEqual({ kind: "left" });
    expect(saved(build.key)).toMatchObject({ url: BUILD, token: "tb" });
    expect(calls.at(-1)).toEqual({ request: `POST ${NEW}/api/auth/logout`, bearer: "Bearer new" });
  });

  it("saves nothing where nobody answers", async () => {
    network({});
    const { build, edit, saved } = device();

    expect(await edit(build.key, { url: NEW, name: "desk" })).toEqual({ kind: "unreachable", moving: true });
    expect(saved(build.key)).toMatchObject({ url: BUILD, name: "build-box" });
  });
});

describe("a server's new name", () => {
  const renamed = { [`GET ${BUILD}/health`]: health("b"), [`PATCH ${BUILD}/api/server`]: json(info("b", "desk")) };

  it("is given to the server where it stands", async () => {
    network(renamed);
    const { build, edit, saved } = device();

    expect(await edit(build.key, { name: "desk" })).toEqual({ kind: "saved" });
    expect(saved(build.key)?.name).toBe("desk");
  });

  it("is not saved where the server does not answer", async () => {
    network({});
    const { build, edit, saved } = device();

    expect(await edit(build.key, { name: "desk" })).toEqual({ kind: "unreachable", moving: false });
    expect(saved(build.key)?.name).toBe("build-box");
  });

  it.each([422, 503])("is not saved where the server answers it with %i", async (status) => {
    network({ [`GET ${BUILD}/health`]: health("b"), [`PATCH ${BUILD}/api/server`]: json({ detail: "no" }, status) });
    const { build, edit, saved } = device();

    expect(await edit(build.key, { name: "desk" })).toMatchObject({ kind: "failed", field: "name", error: { status } });
    expect(saved(build.key)?.name).toBe("build-box");
  });

  it("is not given once the person has left", async () => {
    const left = new AbortController();
    const calls = network({
      ...renamed,
      [`GET ${BUILD}/health`]: () => {
        left.abort();
        return health("b")();
      },
    });
    const { build, edit, saved } = device();

    expect(await edit(build.key, { name: "desk" }, left.signal)).toEqual({ kind: "left" });
    expect(calls).toHaveLength(1);
    expect(saved(build.key)?.name).toBe("build-box");
  });

  it("goes with no sign-in to another server now answering at the same address", async () => {
    const calls = network({ [`GET ${BUILD}/health`]: health("z") });
    const { build, edit } = device();

    expect(await edit(build.key, { name: "desk" })).toEqual({ kind: "other-server", name: null });
    expect(calls).toEqual([{ request: `GET ${BUILD}/health`, bearer: null }]);
  });

  it("stays on this device for a server too old to keep one", async () => {
    const calls = network({ [`GET ${BUILD}/health`]: health() });
    const { build, edit, saved } = device({ old: true });

    expect(await edit(build.key, { name: "desk" })).toEqual({ kind: "saved" });
    expect(saved(build.key)?.name).toBe("desk");
    expect(calls).toHaveLength(1);
  });

  it("is left to give at the new address of a server that moved", async () => {
    network({ [`GET ${NEW}/health`]: health("b"), [`GET ${NEW}/api/server`]: json(info("b", "build-box")) });
    const { build, edit } = device();

    expect(await edit(build.key, { url: NEW, name: "desk" })).toEqual({ kind: "saved", unnamed: { url: NEW, token: "tb" } });
  });

  it("is held for the app to give where the server on screen moved", async () => {
    network({ [`GET ${NEW}/health`]: health("s"), [`GET ${NEW}/api/server`]: json(info("s", "studio-mac")) });
    const { store, studio, edit } = device();

    expect(await edit(studio.key, { url: NEW, name: "desk" })).toEqual({ kind: "saved" });
    expect(store.getSnapshot().host).toBe(NEW);
    expect(store.takeRename("ts", info("s", "studio-mac"))).toBe("desk");
  });

  it("is given by the form where a tab left behind moves the server back to its own address", async () => {
    network({ [`GET ${STUDIO}/health`]: health("s"), [`GET ${STUDIO}/api/server`]: json(info("s", "studio-mac")) });
    const { store, studio, edit, otherTab } = device();
    otherTab().move(studio.key, NEW, "ts");

    expect(await edit(studio.key, { url: STUDIO, name: "desk" }, undefined, store)).toEqual({
      kind: "saved",
      unnamed: { url: STUDIO, token: "ts" },
    });
  });
});
