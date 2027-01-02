import { describe, expect, it } from "vitest";

import { createServerStore, type ServerStoreOptions } from "./servers";
import { MemoryStorage as Fake } from "./test-helpers";
import type { ServerInfo } from "./types";

class MemoryStorage extends Fake implements Storage {
  clear() {
    this.data.clear();
  }
}

const A = "http://100.101.12.7:8787";
const B = "http://100.84.3.19:8787";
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
      ...extra,
    });
  return { local, keys, single, remembered, forgotten, tab };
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
    // Another tab has written A's address and not yet its token.
    keys.host = A;

    const snapshot = tab().getSnapshot();

    expect(snapshot.servers.map((server) => [server.url, server.token])).toEqual([
      [A, "ta"],
      [B, "tb"],
    ]);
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
    expect(onDropped.getSnapshot()).toMatchObject({ current: null, gone: true, token: "" });
  });

  it("keeps its id through a sign-in that could not read one", () => {
    const { tab } = device();
    const store = tab();
    signIn(store, A, "ta", info("a", "studio-mac"));

    signIn(store, A, "tb", null, "other");

    expect(store.getSnapshot().current).toMatchObject({ id: "a", name: "studio-mac", token: "tb" });
  });

  it("drops a server's cached data when signed in to it", () => {
    const { tab, forgotten } = device();

    signIn(tab(), A, "ta", info("a"));

    expect(forgotten).toEqual([A]);
  });
});

describe("a name given at sign-in", () => {
  it("is asked of the server once, which keeps its own name until then", () => {
    const store = device().tab();
    store.signedIn({ url: A, token: "ta", info: info("a", "studio-mac"), name: "host", typed: "desk" });

    expect(store.getSnapshot().current?.name).toBe("studio-mac");
    expect(store.takeRename("ta")).toBe("desk");
    expect(store.takeRename("ta")).toBeNull();
  });

  it("is not asked where the server has it already", () => {
    const store = device().tab();
    store.signedIn({ url: A, token: "ta", info: info("a", "desk"), name: "host", typed: "desk" });

    expect(store.takeRename("ta")).toBeNull();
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

    const ended = store.signOut(a.key);

    expect(ended).toEqual({ url: A, token: "ta" });
    expect(store.getSnapshot()).toMatchObject({ servers: [], current: null, token: "", host: A, gone: true });
    expect(keys.token).toBe("");
    expect(remembered).toEqual([{ url: A, name: "studio-mac" }]);
    expect(forgotten).toContain(A);
  });

  it("leaves the others signed in, and shows in every tab on that server", () => {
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
    expect(other.getSnapshot()).toMatchObject({ current: null, gone: true });
    expect(tab().getSnapshot().host).toBe(B);
  });

  it("does nothing for an entry already gone", () => {
    const { tab } = device();

    expect(tab().signOut("nope")).toBeNull();
  });
});

describe("a refused sign-in", () => {
  it("signs out only the server it came from, and keeps its place", () => {
    const { tab, keys } = device();
    const store = tab();
    signIn(store, A, "ta", info("a"));
    const b = signIn(store, B, "tb", info("b"));

    // A late answer from the server left for B.
    store.refused("ta");

    expect(store.getSnapshot()).toMatchObject({ host: B, token: "tb" });
    expect(store.getSnapshot().servers.map((server) => server.token)).toEqual(["", "tb"]);
    expect(keys.token).toBe("tb");
    expect(b.key).toBe(store.getSnapshot().current?.key);
  });

  it("is the server on screen's sign-in running out", () => {
    const { tab, keys } = device();
    const store = tab();
    const a = signIn(store, A, "ta", info("a"));

    store.refused("ta");

    expect(store.getSnapshot()).toMatchObject({ token: "", gone: false });
    expect(store.getSnapshot().current?.key).toBe(a.key);
    expect(keys.token).toBe("");
  });

  it("with a token since replaced signs nobody out", () => {
    const { tab } = device();
    const store = tab();
    signIn(store, A, "old", info("a"));
    signIn(store, A, "new", info("a"));

    store.refused("old");

    expect(store.getSnapshot().token).toBe("new");
  });
});

describe("storage that fails", () => {
  const broken = () => {
    throw new Error("blocked");
  };

  it("keeps the list in memory for the page's life", () => {
    const { tab } = device();
    const store = tab(new MemoryStorage(), { local: broken, session: broken });

    const a = signIn(store, A, "ta", info("a"));
    signIn(store, B, "tb", info("b"));
    store.switchTo(a.key);

    expect(store.getSnapshot()).toMatchObject({ host: A, token: "ta" });
    expect(store.getSnapshot().servers).toHaveLength(2);
  });

  it("keeps what it cannot write over what is stored", () => {
    const { tab, local } = device();
    const store = tab();
    signIn(store, A, "ta", info("a"));
    local.setItem = broken;

    signIn(store, B, "tb", info("b"));

    expect(store.getSnapshot()).toMatchObject({ host: B, token: "tb" });
    expect(store.getSnapshot().servers).toHaveLength(2);
  });

  it("reads a corrupt list as none, and today's sign-in still moves in", () => {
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
