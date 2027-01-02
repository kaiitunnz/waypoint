import { describe, expect, it } from "vitest";

import { createServerStore, type ServerStoreOptions } from "./servers";
import { MemoryStorage } from "./test-helpers";
import type { ServerInfo } from "./types";

const A = "http://100.101.12.7:8787";
const B = "http://100.84.3.19:8787";
const C = "http://100.77.40.2:8787";
const info = (id: string, name = id): ServerInfo => ({ id, name, version: "1" });

// The keys of a single sign-in, as the builds without the list keep them.
function singleKeys(start: { host?: string; token?: string } = {}) {
  const keys = { host: start.host ?? "", token: start.token ?? "" };
  return {
    keys,
    single: {
      host: () => keys.host,
      token: () => keys.token,
      write: (host: string, token: string) => {
        keys.host = host;
        keys.token = token;
      },
      clearToken: () => {
        keys.token = "";
      },
    },
  };
}

// A device: one shared storage, one store per tab.
function device(start: { host?: string; token?: string } = {}) {
  const local = new MemoryStorage();
  const { keys, single } = singleKeys(start);
  const remembered: { url: string; name: string }[] = [];
  const forgotten: string[] = [];
  const unremembered: string[] = [];
  const clock = { time: 1_000 };
  let made = 0;
  const tab = (session = new MemoryStorage(), extra: Partial<ServerStoreOptions> = {}) =>
    createServerStore({
      local: () => local,
      session: () => session,
      single,
      now: () => (clock.time += 1),
      newKey: () => `k${(made += 1)}`,
      recents: () => [],
      remember: (entry) => remembered.push(entry),
      forget: (url) => forgotten.push(url),
      unremember: (url) => unremembered.push(url),
      ...extra,
    });
  return { local, keys, single, remembered, forgotten, unremembered, tab };
}

const signIn = (store: ReturnType<typeof createServerStore>, url: string, token: string, server: ServerInfo | null = null, name = "host") =>
  store.signedIn({ url, token, info: server, name });

describe("the sign-in of a build that keeps one", () => {
  it("moves in with its address unchanged, so drafts keyed by it stay", () => {
    const { tab } = device({ host: A, token: "ta" });

    const snapshot = tab().getSnapshot();

    expect(snapshot.servers).toHaveLength(1);
    expect(snapshot.current).toMatchObject({ id: null, url: A, token: "ta", name: "100.101.12.7" });
    expect(snapshot).toMatchObject({ host: A, token: "ta", gone: false });
  });

  it("is nothing where no token is stored", () => {
    const { tab } = device({ host: A });

    expect(tab().getSnapshot()).toMatchObject({ servers: [], current: null, host: "", token: "", gone: false });
  });

  it("is taken on the entry at its address, keeping key, id and name", () => {
    const { tab, keys } = device();
    signIn(tab(), A, "old", info("a", "studio-mac"));
    keys.token = "from-v1";

    const snapshot = tab().getSnapshot();

    expect(snapshot.servers).toHaveLength(1);
    expect(snapshot.current).toMatchObject({ key: "k1", id: "a", name: "studio-mac", token: "from-v1" });
  });

  it("is never a token an entry already holds, so a half-written pair misfiles nothing", () => {
    const { tab, keys } = device();
    const store = tab();
    signIn(store, A, "ta", info("a"));
    signIn(store, B, "tb", info("b"));
    // Another tab has written B's address and not yet its token, which is still A's.
    keys.host = B;
    keys.token = "ta";

    const snapshot = tab().getSnapshot();

    expect(snapshot.servers.map((server) => [server.url, server.token])).toEqual([
      [A, "ta"],
      [B, "tb"],
    ]);
  });

  it("is not taken back once its entry has gone into another", () => {
    const { tab, keys } = device();
    const first = tab();
    const old = signIn(first, A, "ta");
    signIn(tab(), B, "tb", info("a"));

    // The tab on the old entry learns it is the server last signed in to.
    first.identify("ta", info("a"));

    expect(keys).toEqual({ host: B, token: "tb" });
    const next = tab().getSnapshot();
    expect(next.servers.map((server) => server.url)).toEqual([A]);
    expect(next.current?.key).toBe(old.key);
  });
});

describe("switching between servers", () => {
  it("keeps every sign-in and asks for no password", () => {
    const { tab, keys } = device();
    const store = tab();
    const a = signIn(store, A, "ta", info("a"));
    const b = signIn(store, B, "tb", info("b"));

    store.switchTo(a.key);
    expect(store.getSnapshot()).toMatchObject({ host: A, token: "ta" });
    // The single keys follow, for the other builds on this origin.
    expect(keys).toEqual({ host: A, token: "ta" });

    store.switchTo(b.key);
    expect(store.getSnapshot()).toMatchObject({ host: B, token: "tb" });
    expect(keys).toEqual({ host: B, token: "tb" });
  });

  it("does not move another tab, and a new tab opens on the last one used", () => {
    const { tab } = device();
    const first = tab();
    const a = signIn(first, A, "ta", info("a"));
    const session = new MemoryStorage();
    const second = tab(session);
    expect(second.getSnapshot().host).toBe(A);

    signIn(first, B, "tb", info("b"));

    expect(second.getSnapshot()).toMatchObject({ host: A, token: "ta" });
    // The same tab after a reload keeps its server; another starts on the last one used.
    expect(tab(session).getSnapshot().current?.key).toBe(a.key);
    expect(tab().getSnapshot().host).toBe(B);
  });

  it("undoes nothing another tab has done", () => {
    const { tab } = device();
    const first = tab();
    const a = signIn(first, A, "ta", info("a"));
    const stale = tab();
    stale.getSnapshot();
    signIn(first, B, "tb", info("b"));

    stale.switchTo(a.key);

    expect(stale.getSnapshot().servers.map((server) => server.url)).toEqual([A, B]);
  });
});

describe("one server, one entry", () => {
  it("takes the newer address of a server signed in to again", () => {
    const { tab } = device();
    const store = tab();
    const first = signIn(store, A, "old", info("a", "studio-mac"));

    const again = signIn(store, "http://studio-mac:8787", "new", info("a", "studio-mac"));

    expect(again.key).toBe(first.key);
    expect(store.getSnapshot().servers).toHaveLength(1);
    expect(store.getSnapshot()).toMatchObject({ host: "http://studio-mac:8787", token: "new" });
  });

  it("gives an address to the server last signed in to there", () => {
    const { tab } = device();
    const store = tab();
    signIn(store, A, "ta", info("a"));

    signIn(store, A, "tz", info("z"));

    expect(store.getSnapshot().servers.map((server) => [server.id, server.url, server.token])).toEqual([["z", A, "tz"]]);
  });

  it("keys a server too old to say by its address, and learns its id once it is updated", () => {
    const { tab } = device();
    const store = tab();
    const known = signIn(store, A, "ta", info("a", "studio-mac"));
    const old = signIn(store, "http://studio-mac:8787", "told", null, "studio-mac.local");
    expect(old).toMatchObject({ id: null, name: "studio-mac.local" });
    const onDropped = tab(new MemoryStorage());
    store.switchTo(known.key);
    onDropped.getSnapshot();
    store.switchTo(old.key);

    // The old one is updated, and turns out to be the server already known.
    store.identify("told", info("a", "studio-mac"));

    expect(store.getSnapshot().servers.map((server) => [server.key, server.id, server.name])).toEqual([[old.key, "a", "studio-mac"]]);
    expect(onDropped.getSnapshot()).toMatchObject({ current: { key: old.key }, gone: false });
  });

  it("keeps the entry on screen when another turns out to be the same server", () => {
    const { tab } = device();
    const store = tab();
    signIn(store, A, "ta");
    const shown = signIn(store, B, "tb", info("a"));

    // A check of the entry not on screen, once that server can say who it is.
    store.identify("ta", info("a", "studio-mac"));

    const snapshot = store.getSnapshot();
    expect(snapshot).toMatchObject({ host: B, token: "tb", gone: false });
    expect(snapshot.servers.map((server) => [server.key, server.name])).toEqual([[shown.key, "studio-mac"]]);
  });

  it("gives the entry it keeps the other's sign-in where its own ran out", () => {
    const { tab } = device();
    const store = tab();
    signIn(store, A, "ta");
    signIn(store, B, "tb", info("a"));
    store.refused("tb", B);

    store.identify("ta", info("a"));

    expect(store.getSnapshot()).toMatchObject({ host: B, token: "ta", gone: false });
  });

  it("keeps its place in the list when signed in to again", () => {
    const { tab } = device();
    const store = tab();
    signIn(store, A, "ta", info("a"));
    signIn(store, B, "tb", info("b"));

    signIn(store, A, "tc", info("a"));

    expect(store.getSnapshot().servers.map((server) => server.url)).toEqual([A, B]);
  });

  it("keeps its id through a sign-in that could not read one", () => {
    const { tab } = device();
    const store = tab();
    signIn(store, A, "ta", info("a", "studio-mac"));

    signIn(store, A, "tb", null, "other");

    expect(store.getSnapshot().current).toMatchObject({ id: "a", name: "studio-mac", token: "tb" });
  });

  it("drops what is cached only at an address that changes hands", () => {
    const { tab, forgotten } = device();
    const store = tab();

    signIn(store, A, "ta", info("a"));
    signIn(store, A, "again", info("a"));

    expect(forgotten).toEqual([A]);
    signIn(store, A, "tz", info("z"));
    expect(forgotten).toEqual([A, A]);
    signIn(store, B, "moved", info("z"));
    expect(forgotten).toEqual([A, A, B]);
  });

  it("keeps the entry of a server updated since it was too old to say its id", () => {
    const store = device().tab();
    const old = signIn(store, A, "ta");

    const updated = signIn(store, A, "tb", info("a"));

    expect(updated.key).toBe(old.key);
    expect(store.getSnapshot().servers).toHaveLength(1);
  });

  it("notes the address among the recent hosts, under the server's name", () => {
    const { tab, remembered } = device();

    signIn(tab(), A, "ta", info("a", "studio-mac"));

    expect(remembered).toEqual([{ url: A, name: "studio-mac" }]);
  });
});

describe("a name given at sign-in", () => {
  it("is asked of the server once, which keeps its own name until then", () => {
    const store = device().tab();
    store.signedIn({ url: A, token: "ta", info: info("a", "studio-mac"), name: "host", typed: "desk" });

    expect(store.getSnapshot().current?.name).toBe("studio-mac");
    expect(store.takeRename("ta", info("a", "studio-mac"))).toBe("desk");
    expect(store.takeRename("ta", info("a", "studio-mac"))).toBeNull();
  });

  it("is still asked where the server could not be read, and not of one too old to keep it", () => {
    const store = device().tab();
    store.signedIn({ url: A, token: "ta", info: null, name: "host", typed: "desk" });
    store.signedIn({ url: B, token: "tb", info: null, name: "host", typed: "desk" });

    expect(store.takeRename("ta", undefined)).toBe("desk");
    expect(store.takeRename("tb", null)).toBeNull();
  });

  it("is not asked where the server has it already", () => {
    const store = device().tab();
    store.signedIn({ url: A, token: "ta", info: info("a", "desk"), name: "host", typed: "desk" });

    expect(store.takeRename("ta", info("a", "desk"))).toBeNull();
  });

  it("names a server too old to keep one, on this device", () => {
    const store = device().tab();
    signIn(store, A, "old", null, "100.101.12.7");
    store.signedIn({ url: A, token: "ta", info: null, name: "100.101.12.7", typed: "desk" });

    expect(store.getSnapshot().current?.name).toBe("desk");
  });
});

describe("signing out", () => {
  it("leaves an ordinary recent host, and ends the sign-in it returns", () => {
    const { tab, keys, remembered, forgotten } = device();
    const store = tab();
    const a = signIn(store, A, "ta", info("a", "studio-mac"));
    remembered.length = 0;
    forgotten.length = 0;

    const ended = store.signOut(a.key);

    expect(ended).toEqual({ url: A, token: "ta" });
    expect(store.getSnapshot()).toMatchObject({ servers: [], current: null, token: "", host: A, gone: true });
    expect(keys.token).toBe("");
    expect(remembered).toEqual([{ url: A, name: "studio-mac" }]);
    expect(forgotten).toEqual([A]);
  });

  it("leaves the others signed in, and moves every tab on that server to one of them", () => {
    const { tab, keys } = device();
    const store = tab();
    const a = signIn(store, A, "ta", info("a"));
    const other = tab();
    other.getSnapshot();
    signIn(store, B, "tb", info("b"));
    expect(keys.token).toBe("tb");

    store.signOut(a.key);

    expect(keys).toEqual({ host: B, token: "tb" });
    expect(store.getSnapshot()).toMatchObject({ host: B, token: "tb" });
    expect(other.getSnapshot()).toMatchObject({ host: B, token: "tb", gone: false });
    expect(tab().getSnapshot().host).toBe(B);
  });

  it("leaves a new tab, and the other builds, on the server used last of those signed in", () => {
    const { tab, keys } = device();
    const store = tab();
    const a = signIn(store, A, "ta", info("a"));
    signIn(store, B, "tb", info("b"));
    const c = signIn(store, C, "tc", info("c"));
    // A is added before B and used after it.
    store.switchTo(a.key);
    store.switchTo(c.key);

    store.signOut(c.key);

    expect(tab().getSnapshot().current?.key).toBe(a.key);
    expect(keys).toEqual({ host: A, token: "ta" });
  });

  it("leaves a tab with nowhere to go where every other sign-in has run out", () => {
    const { tab } = device();
    const store = tab();
    const a = signIn(store, A, "ta", info("a"));
    signIn(store, B, "tb", info("b"));
    store.refused("tb", B);
    store.switchTo(a.key);

    store.signOut(a.key);

    expect(store.getSnapshot()).toMatchObject({ current: null, gone: true, token: "" });
  });

  it("does nothing for an entry already gone", () => {
    const { tab } = device();

    expect(tab().signOut("nope")).toBeNull();
  });
});

describe("which servers a tab lists", () => {
  function three() {
    const held = device();
    const store = held.tab();
    const a = signIn(store, A, "ta", info("a"));
    const b = signIn(store, B, "tb", info("b"));
    const c = signIn(store, C, "tc", info("c"));
    return { ...held, store, a, b, c };
  }

  it("leaves out any of them, and shows every one again", () => {
    const { store, a, b } = three();

    store.setListed(a.key, false);
    store.setListed(b.key, false);
    expect(store.getSnapshot()).toMatchObject({ host: C, hidden: [a.key, b.key] });
    store.setListed(a.key, true);
    expect(store.getSnapshot().hidden).toEqual([b.key]);

    store.listAll();
    expect(store.getSnapshot().hidden).toEqual([]);
  });

  it("keeps one listed", () => {
    const { store, a, b, c } = three();
    store.setListed(a.key, false);
    store.setListed(b.key, false);

    store.setListed(c.key, false);

    expect(store.getSnapshot().hidden).toEqual([a.key, b.key]);
  });

  it("lists one alone, and shows it", () => {
    const { store, a, b, c } = three();

    store.showOnly(b.key);

    expect(store.getSnapshot()).toMatchObject({ host: B, hidden: [a.key, c.key] });
    // A switch leaves the lists as they are.
    store.switchTo(a.key);
    expect(store.getSnapshot()).toMatchObject({ host: A, hidden: [a.key, c.key] });
  });

  it("is each tab's own, and a new tab opens as the last choice left it", () => {
    const { store, a, b, c, tab } = three();
    const other = tab();
    other.getSnapshot();

    store.showOnly(a.key);

    expect(other.getSnapshot()).toMatchObject({ host: C, hidden: [] });
    expect(tab().getSnapshot()).toMatchObject({ host: A, hidden: [b.key, c.key] });
  });

  it("changes a tab's own list, not the one another tab left", () => {
    const { store, a, b, c, tab } = three();
    const other = tab();
    other.getSnapshot();
    // The shared choice for new tabs is now the other tab's.
    other.setListed(a.key, false);

    store.setListed(b.key, false);
    expect(store.getSnapshot().hidden).toEqual([b.key]);

    other.setListed(c.key, false);
    store.switchTo(c.key);
    expect(store.getSnapshot().hidden).toEqual([b.key]);

    signIn(store, C, "tc2", info("c"));
    expect(store.getSnapshot().hidden).toEqual([b.key]);
  });

  it("lists a server signed in to, new or again", () => {
    const { store, a, c } = three();
    store.showOnly(a.key);

    signIn(store, B, "tb2", info("b"));

    expect(store.getSnapshot()).toMatchObject({ host: B, hidden: [c.key] });
    const d = "http://100.9.9.9:8787";
    signIn(store, d, "td", info("d"));
    expect(store.getSnapshot().hidden).toEqual([c.key]);
  });

  it("hides nothing once only the hidden ones, or one server, would be left", () => {
    const { store, a, b, c, tab } = three();
    store.showOnly(a.key);
    const other = tab();
    other.getSnapshot();

    store.signOut(a.key);

    expect(store.getSnapshot().hidden).toEqual([]);
    expect(other.getSnapshot().hidden).toEqual([]);
    store.setListed(b.key, false);
    store.signOut(c.key);
    expect(store.getSnapshot()).toMatchObject({ hidden: [], servers: [{ key: b.key }] });
  });
});

describe("a refused sign-in", () => {
  it("signs out only the server it came from, and keeps its place", () => {
    const { tab, keys } = device();
    const store = tab();
    signIn(store, A, "ta", info("a"));
    const b = signIn(store, B, "tb", info("b"));

    // A late answer from the server left for B.
    store.refused("ta", A);

    expect(store.getSnapshot()).toMatchObject({ host: B, token: "tb" });
    expect(store.getSnapshot().servers.map((server) => server.token)).toEqual(["", "tb"]);
    expect(keys.token).toBe("tb");
    expect(b.key).toBe(store.getSnapshot().current?.key);
  });

  it("is the server on screen's sign-in running out", () => {
    const { tab, keys } = device();
    const store = tab();
    const a = signIn(store, A, "ta", info("a"));

    store.refused("ta", A);

    expect(store.getSnapshot()).toMatchObject({ token: "", gone: false });
    expect(store.getSnapshot().current?.key).toBe(a.key);
    expect(keys.token).toBe("");
  });

  it("with a token since replaced signs nobody out", () => {
    const { tab } = device();
    const store = tab();
    signIn(store, A, "old", info("a"));
    signIn(store, A, "new", info("a"));

    store.refused("old", A);

    expect(store.getSnapshot().token).toBe("new");
  });
});

describe("storage that fails", () => {
  const refuse = () => {
    throw new Error("full");
  };

  it("keeps the list in memory for the page's life", () => {
    const { tab } = device();
    const store = tab(new MemoryStorage(), { local: () => null, session: () => null });

    const a = signIn(store, A, "ta", info("a"));
    signIn(store, B, "tb", info("b"));
    store.switchTo(a.key);

    expect(store.getSnapshot()).toMatchObject({ host: A, token: "ta" });
    expect(store.getSnapshot().servers).toHaveLength(2);
  });

  it("prefers what it could not write to what is stored", () => {
    const { tab, local } = device();
    const store = tab();
    signIn(store, A, "ta", info("a"));
    local.setItem = refuse;

    signIn(store, B, "tb", info("b"));

    expect(store.getSnapshot()).toMatchObject({ host: B, token: "tb" });
    expect(store.getSnapshot().servers).toHaveLength(2);
  });

  it("reads a corrupt list as none, and the single stored sign-in still moves in", () => {
    const { tab, local } = device({ host: A, token: "ta" });
    local.setItem("waypoint.servers", "{not json");

    expect(tab().getSnapshot()).toMatchObject({ host: A, token: "ta" });
  });

  it("drops only the entries it cannot read", () => {
    const { tab, local } = device();
    local.setItem(
      "waypoint.servers",
      JSON.stringify({ v: 1, servers: [null, { key: "k", url: A, token: "ta" }, { url: B }], last: "k" }),
    );

    expect(tab().getSnapshot().servers).toEqual([{ key: "k", id: null, url: A, name: A, token: "ta", lastUsedAt: 0 }]);
  });
});

it("keeps one snapshot while nothing changes", () => {
  const { tab } = device({ host: A, token: "ta" });
  const store = tab();

  expect(store.getSnapshot()).toBe(store.getSnapshot());
});

describe("a server that moves", () => {
  it("keeps its entry, and the tab showing it goes with it", () => {
    const { tab, keys, remembered, forgotten, unremembered } = device();
    const store = tab();
    const a = signIn(store, A, "ta", info("a", "studio-mac"));

    store.move(a.key, C, "tc");

    expect(store.getSnapshot()).toMatchObject({ host: C, token: "tc", servers: [{ key: a.key, id: "a", url: C }] });
    expect(keys).toEqual({ host: C, token: "tc" });
    // Nothing cached for the new address is its own, and the old one is no recent host.
    expect(forgotten).toContain(C);
    expect(unremembered).toEqual([A]);
    expect(remembered.at(-1)).toEqual({ url: C, name: "studio-mac" });
  });

  it("takes the place of the entry at its new address, and the tab showing that one", () => {
    const { tab } = device();
    const store = tab();
    const a = signIn(store, A, "ta", info("a"));
    signIn(store, B, "tb", info("b"));
    store.switchTo(a.key);
    const b = store.getSnapshot().servers[1];

    // The tab shows another entry now, so it is mounted afresh and gives the name.
    expect(store.move(b.key, A, "tb", "desk")).toBe(true);

    expect(store.getSnapshot()).toMatchObject({ host: A, token: "tb", current: { key: b.key }, servers: [{ key: b.key }] });
    expect(tab().getSnapshot().current?.key).toBe(b.key);
  });

  it("leaves a tab on its own server when another one moves", () => {
    const { tab } = device();
    const store = tab();
    signIn(store, A, "ta", info("a"));
    const b = signIn(store, B, "tb", info("b"));
    store.switchTo(store.getSnapshot().servers[0].key);

    expect(store.move(b.key, C, "tb", "gpu-box")).toBe(false);

    expect(store.getSnapshot()).toMatchObject({ host: A, token: "ta" });
    expect(store.takeRename("tb", info("b"))).toBeNull();
  });

  it("holds the name for the tab it mounts afresh, and for no other", () => {
    const { tab } = device();
    const first = tab();
    const a = signIn(first, A, "ta", info("a"));
    const second = tab();
    second.getSnapshot();

    expect(first.move(a.key, C, "ta", "desk")).toBe(true);
    expect(first.takeRename("ta", info("a"))).toBe("desk");
    // The other tab is still at the address it moves the server back to.
    expect(second.move(a.key, A, "ta", "desk")).toBe(false);
    expect(second.takeRename("ta", info("a"))).toBeNull();
  });

  it("leaves another tab at the old address with the sign-in it had there", () => {
    const { tab } = device();
    const first = tab();
    const a = signIn(first, A, "old", info("a"));
    const second = tab();
    second.getSnapshot();

    first.move(a.key, C, "new");

    expect(second.getSnapshot()).toMatchObject({ host: A, token: "old", current: { url: C, token: "new" } });
    second.switchTo(a.key);
    expect(second.getSnapshot()).toMatchObject({ host: C, token: "new" });
  });

  it("gives a tab still at the server's address the sign-in made there since", () => {
    const { tab } = device();
    const first = tab();
    signIn(first, A, "old", info("a"));
    const second = tab();
    second.getSnapshot();

    signIn(first, A, "new", info("a"));

    expect(second.getSnapshot()).toMatchObject({ host: A, token: "new" });
  });

  it("signs a tab left behind out of the old address alone when it is refused there", () => {
    const { tab } = device();
    const first = tab();
    const a = signIn(first, A, "old", info("a"));
    const second = tab();
    second.getSnapshot();
    first.move(a.key, C, "new");
    second.getSnapshot();

    second.refused("old", A);

    expect(second.getSnapshot()).toMatchObject({ host: A, token: "" });
    expect(first.getSnapshot()).toMatchObject({ host: C, token: "new" });
  });

  it("keeps its sign-in where whatever took the old address refuses it", () => {
    const { tab, keys } = device();
    const first = tab();
    const a = signIn(first, A, "ta", info("a"));
    const second = tab();
    second.getSnapshot();
    first.move(a.key, C, "ta");
    second.getSnapshot();

    second.refused("ta", `${A}/api/server`);

    expect(second.getSnapshot()).toMatchObject({ host: A, token: "" });
    expect(first.getSnapshot()).toMatchObject({ host: C, token: "ta" });
    expect(keys).toEqual({ host: C, token: "ta" });
  });
});

describe("naming stored text", () => {
  it("files by the device's key until the server says its id, then by the id", () => {
    const { tab } = device({ host: A, token: "ta" });
    const filed: { key: string; ref: string; urls: string[] }[][] = [];
    const store = tab(undefined, { file: (servers) => filed.push(servers) });

    const { current } = store.getSnapshot();
    expect(filed.at(-1)).toEqual([{ key: current!.key, ref: current!.key, urls: [A, A] }]);

    store.identify("ta", info("a", "studio-mac"));
    store.getSnapshot();

    expect(filed.at(-1)).toEqual([{ key: current!.key, ref: "a", urls: [A, A] }]);
  });

  it("names an address a tab was left on after its server moved", () => {
    const { tab } = device();
    const left = new MemoryStorage();
    signIn(tab(left), A, "ta", info("a"));
    const other = tab();
    other.move(other.getSnapshot().servers[0].key, B, "ta2");
    const filed: { key: string; ref: string; urls: string[] }[][] = [];

    tab(left, { file: (servers) => filed.push(servers) }).getSnapshot();

    expect(filed.at(-1)).toEqual([expect.objectContaining({ ref: "a", urls: [B, A] })]);
  });
});

describe("the text of an entry that leaves the list", () => {
  const handedOn = (start?: { host?: string; token?: string }) => {
    const made = device(start);
    const refiled: [string, string][] = [];
    const tab = (session = new MemoryStorage()) => made.tab(session, { refile: (from, to) => refiled.push([from, to]) });
    return { tab, refiled };
  };

  it("goes to the entry a merge keeps", () => {
    const { tab, refiled } = handedOn({ host: B, token: "tb" });
    const store = tab();
    const adopted = store.getSnapshot().servers[0].key;
    const known = signIn(store, A, "ta", info("a"));

    store.identify("tb", info("a"));

    expect(refiled).toEqual([[adopted, "a"]]);
    expect(store.getSnapshot().servers.map((server) => server.key)).toEqual([known.key]);
  });

  it("goes to whatever signs in at the address of one without an id", () => {
    const { tab, refiled } = handedOn();
    const store = tab();
    const old = signIn(store, A, "ta");

    signIn(store, B, "tb", info("b"));
    store.move(store.getSnapshot().current!.key, A, "tb2");

    expect(refiled).toEqual([[old.key, "b"]]);
  });

  it("goes back under its address when one without an id is signed out", () => {
    const { tab, refiled } = handedOn();
    const store = tab();
    const old = signIn(store, A, "ta");

    store.signOut(old.key);

    expect(refiled).toEqual([[old.key, A]]);
  });

  it("stays under the id of a server that has one", () => {
    const { tab, refiled } = handedOn();
    const store = tab();
    const known = signIn(store, A, "ta", info("a"));

    store.signOut(known.key);
    signIn(store, A, "tz", info("z"));

    expect(refiled).toEqual([]);
  });
});
