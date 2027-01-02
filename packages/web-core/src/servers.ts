"use client";

// The servers this device is signed in to, each with its own sign-in. The list is shared by every
// tab; which one a tab shows, and at what address, is the tab's own.

import { describeHost } from "./hostPicker";
import { readRecentHosts, writeRecentHost, type RecentHost } from "./recentHosts";
import { clearSessionHistory } from "./sessionHistory";
import { clearToken, readSavedHost, readToken, writeHost, writeToken } from "./store";
import { browserStorage, windowStorage } from "./storedFlag";
import type { ServerInfo } from "./types";

const SERVERS_KEY = "waypoint.servers";
const TAB_KEY = "waypoint.server";

export interface SavedServer {
  // This device's name for the entry, which never changes.
  key: string;
  // The server's own id; null where it is too old to say one.
  id: string | null;
  url: string;
  name: string;
  // Empty once the sign-in ran out.
  token: string;
  lastUsedAt: number;
}

interface State {
  v: 1;
  // In the order added.
  servers: SavedServer[];
  // The one a new tab opens on.
  last: string | null;
  // The token last written to the keys of one sign-in, which other builds read and write.
  mirrored: string;
}

interface Tab {
  key: string;
  url: string;
}

export interface ServersSnapshot {
  servers: SavedServer[];
  // The server this tab shows; null with none, or once it is gone.
  current: SavedServer | null;
  // The address this tab reaches it at, kept until the tab itself changes it; "" with none.
  host: string;
  token: string;
  // The tab's server has been signed out since it was shown.
  gone: boolean;
}

// The keys of a single sign-in: `waypoint.host` and `waypoint.token`.
export interface SingleSignIn {
  host: () => string;
  token: () => string;
  write: (host: string, token: string) => void;
  clearToken: () => void;
}

export interface ServerStoreOptions {
  local?: () => Storage | null;
  session?: () => Storage | null;
  single?: SingleSignIn;
  now?: () => number;
  newKey?: () => string;
  recents?: () => RecentHost[];
  remember?: (entry: { url: string; name: string }) => void;
  // A server's cached data is no longer this device's to show.
  forget?: (url: string) => void;
}

const singleSignIn: SingleSignIn = {
  host: () => {
    try {
      return readSavedHost();
    } catch {
      return "";
    }
  },
  token: () => {
    try {
      return readToken();
    } catch {
      return "";
    }
  },
  write: (host, token) => {
    try {
      writeHost(host);
      if (token) writeToken(token);
      else clearToken();
    } catch {
      return;
    }
  },
  clearToken: () => {
    try {
      clearToken();
    } catch {
      return;
    }
  },
};

const empty = (): State => ({ v: 1, servers: [], last: null, mirrored: "" });

// The same address: scheme, host and port.
export function sameOrigin(a: string, b: string): boolean {
  try {
    return new URL(a).origin === new URL(b).origin;
  } catch {
    return a === b;
  }
}

function parseServer(raw: unknown): SavedServer | null {
  if (typeof raw !== "object" || raw === null) return null;
  const { key, id, url, name, token, lastUsedAt } = raw as Record<string, unknown>;
  if (typeof key !== "string" || !key || typeof url !== "string" || !url) return null;
  return {
    key,
    id: typeof id === "string" && id ? id : null,
    url,
    name: typeof name === "string" && name ? name : url,
    token: typeof token === "string" ? token : "",
    lastUsedAt: typeof lastUsedAt === "number" && Number.isFinite(lastUsedAt) ? lastUsedAt : 0,
  };
}

function parseState(raw: string | null): State {
  if (raw === null) return empty();
  try {
    const value: unknown = JSON.parse(raw);
    if (typeof value !== "object" || value === null) return empty();
    const { servers, last, mirrored } = value as Record<string, unknown>;
    const parsed = (Array.isArray(servers) ? servers : []).map(parseServer).filter((server) => server !== null);
    return {
      v: 1,
      servers: parsed.filter((server, index) => parsed.findIndex((other) => other.key === server.key) === index),
      last: typeof last === "string" ? last : null,
      mirrored: typeof mirrored === "string" ? mirrored : "",
    };
  } catch {
    return empty();
  }
}

function parseTab(raw: string | null): Tab | null {
  if (raw === null) return null;
  try {
    const value: unknown = JSON.parse(raw);
    if (typeof value !== "object" || value === null) return null;
    const { key, url } = value as Record<string, unknown>;
    return typeof key === "string" && typeof url === "string" ? { key, url } : null;
  } catch {
    return null;
  }
}

export function createServerStore({
  local = browserStorage,
  session = windowStorage,
  single = singleSignIn,
  now = Date.now,
  newKey = () => Math.random().toString(36).slice(2, 10),
  recents = readRecentHosts,
  remember = writeRecentHost,
  forget = clearSessionHistory,
}: ServerStoreOptions = {}) {
  const listeners = new Set<() => void>();
  // Held in memory only where storage fails.
  let unsaved: string | null = null;
  let unsavedTab: string | null = null;
  let adopted = false;
  let cached: { signature: string; snapshot: ServersSnapshot } | null = null;
  // Names asked for at a sign-in, by its token, until the server has been given them.
  const renames = new Map<string, string>();

  const emit = () => {
    for (const listener of listeners) listener();
  };

  function readRaw(): string | null {
    if (unsaved !== null) return unsaved;
    try {
      return local()?.getItem(SERVERS_KEY) ?? null;
    } catch {
      return null;
    }
  }

  // Every change starts from what is stored now, so a tab that has slept undoes nothing.
  function update(change: (state: State) => void): void {
    const state = parseState(readRaw());
    const before = JSON.stringify(state);
    change(state);
    const after = JSON.stringify(state);
    if (after === before) return;
    try {
      const storage = local();
      if (!storage) throw new Error("no storage");
      storage.setItem(SERVERS_KEY, after);
      unsaved = null;
    } catch {
      unsaved = after;
    }
  }

  function readTab(): Tab | null {
    try {
      return parseTab(unsavedTab ?? session()?.getItem(TAB_KEY) ?? null);
    } catch {
      return parseTab(unsavedTab);
    }
  }

  function writeTab(tab: Tab): void {
    const raw = JSON.stringify(tab);
    try {
      const storage = session();
      if (!storage) throw new Error("no storage");
      storage.setItem(TAB_KEY, raw);
      unsavedTab = null;
    } catch {
      unsavedTab = raw;
    }
  }

  // Writes the server a new tab opens on to the keys of a single sign-in, for the other builds on
  // this origin.
  function mirror(): void {
    update((state) => {
      const server = state.servers.find((entry) => entry.key === state.last);
      if (!server) return;
      single.write(server.url, server.token);
      state.mirrored = server.token;
    });
  }

  // Takes in the sign-in stored under `waypoint.host` and `waypoint.token`, which v1 and older
  // builds write. Only on first use, and never a token an entry holds, so a half-written pair from
  // another tab cannot file one server's token under another's address.
  function adopt(): void {
    if (adopted) return;
    adopted = true;
    const token = single.token();
    const url = single.host();
    if (!token || !url) return;
    update((state) => {
      if (token === state.mirrored || state.servers.some((server) => server.token === token)) return;
      let server = state.servers.find((entry) => sameOrigin(entry.url, url));
      if (server) {
        server.token = token;
        server.lastUsedAt = now();
      } else {
        server = { key: newKey(), id: null, url, name: describeHost(url, { recents: recents() }), token, lastUsedAt: now() };
        state.servers.push(server);
      }
      state.last = server.key;
      state.mirrored = token;
    });
  }

  function getSnapshot(): ServersSnapshot {
    adopt();
    const raw = readRaw();
    const state = parseState(raw);
    let tab = readTab();
    // A tab takes the last server used once, and then keeps its own.
    if (!tab) {
      const last = state.servers.find((server) => server.key === state.last);
      if (last) {
        tab = { key: last.key, url: last.url };
        writeTab(tab);
      }
    }
    const signature = `${raw}\n${JSON.stringify(tab)}`;
    if (cached?.signature === signature) return cached.snapshot;
    const current = tab ? (state.servers.find((server) => server.key === tab.key) ?? null) : null;
    const snapshot: ServersSnapshot = {
      servers: state.servers,
      current,
      host: tab?.url ?? "",
      token: current?.token ?? "",
      gone: tab !== null && current === null,
    };
    cached = { signature, snapshot };
    return snapshot;
  }

  function subscribe(listener: () => void): () => void {
    listeners.add(listener);
    if (typeof window !== "undefined") window.addEventListener("storage", listener);
    return () => {
      listeners.delete(listener);
      if (typeof window !== "undefined") window.removeEventListener("storage", listener);
    };
  }

  // Shows the server `key` in this tab.
  function switchTo(key: string): void {
    adopt();
    let url = "";
    update((state) => {
      const server = state.servers.find((entry) => entry.key === key);
      if (!server) return;
      server.lastUsedAt = now();
      state.last = key;
      url = server.url;
    });
    if (!url) return;
    writeTab({ key, url });
    mirror();
    emit();
  }

  // A sign-in that succeeded: the server's own id makes one entry of all its addresses, and an
  // address belongs to the server last signed in to there. `name` is what to call a server too old
  // to say, and `typed` the name the person gave it there. The tab shows it.
  function signedIn({
    url,
    token,
    info,
    name,
    typed = "",
  }: {
    url: string;
    token: string;
    info: ServerInfo | null;
    name: string;
    typed?: string;
  }): SavedServer {
    adopt();
    // The server keeps its own name until it is told; one too old to have it is named here alone.
    if (typed && typed !== info?.name) renames.set(token, typed);
    let saved: SavedServer | null = null;
    update((state) => {
      const known =
        (info ? state.servers.find((server) => server.id === info.id) : undefined) ??
        state.servers.find((server) => sameOrigin(server.url, url) && (!info || !server.id || server.id === info.id));
      const server: SavedServer = {
        key: known?.key ?? newKey(),
        id: info?.id ?? known?.id ?? null,
        url,
        token,
        name: info?.name ?? (typed || known?.name || name),
        lastUsedAt: now(),
      };
      const replaced = (other: SavedServer) =>
        other.key === server.key || sameOrigin(other.url, url) || (info !== null && other.id === info.id);
      const place = state.servers.findIndex((other) => other.key === server.key);
      const kept = state.servers.filter((other) => !replaced(other));
      kept.splice(place < 0 ? kept.length : Math.min(place, kept.length), 0, server);
      state.servers = kept;
      state.last = server.key;
      saved = server;
    });
    const server = saved as unknown as SavedServer;
    forget(url);
    writeTab({ key: server.key, url });
    mirror();
    emit();
    return server;
  }

  // The name to give the server signed in with `token`, answered once. `info` is what it says of
  // itself: null from one too old to keep a name, which is named on this device alone, and
  // undefined where it could not be read.
  function takeRename(token: string, info: ServerInfo | null | undefined): string | null {
    const name = renames.get(token) ?? null;
    renames.delete(token);
    return info === null || info?.name === name ? null : name;
  }

  // What the server signed in with `token` says of itself.
  function identify(token: string, info: ServerInfo): void {
    update((state) => {
      const asked = state.servers.find((entry) => entry.token === token);
      if (!asked) return;
      // One server, one entry. The one this tab shows stays, else the one a new tab opens on, so
      // asking another about itself takes neither off the screen.
      const same = state.servers.filter((entry) => entry === asked || entry.id === info.id);
      const shown = readTab()?.key;
      const server = same.find((entry) => entry.key === shown) ?? same.find((entry) => entry.key === state.last) ?? asked;
      server.id = info.id;
      server.name = info.name;
      server.token ||= token;
      state.servers = state.servers.filter((entry) => entry === server || !same.includes(entry));
      if (!state.servers.some((entry) => entry.key === state.last)) state.last = server.key;
    });
    emit();
  }

  // Signs out on this device: the server leaves the list and stays an ordinary recent host. Returns
  // the sign-in to end on the server too.
  function signOut(key: string): { url: string; token: string } | null {
    let signedOut: SavedServer | null = null;
    let moved = false;
    update((state) => {
      const server = state.servers.find((entry) => entry.key === key);
      if (!server) return;
      signedOut = server;
      state.servers = state.servers.filter((entry) => entry !== server);
      if (state.last === key) {
        const signedIn = state.servers.filter((entry) => entry.token).sort((a, b) => b.lastUsedAt - a.lastUsedAt);
        state.last = signedIn[0]?.key ?? null;
        moved = true;
      }
    });
    const server = signedOut as unknown as SavedServer | null;
    if (!server) return null;
    if (server.token && single.token() === server.token) single.clearToken();
    if (moved) mirror();
    remember({ url: server.url, name: server.name });
    forget(server.url);
    emit();
    return { url: server.url, token: server.token };
  }

  // A server refused the sign-in `token`. Tokens are random per sign-in, so an answer that comes
  // late, or from another server, signs nothing else out.
  function refused(token: string): void {
    if (!token) return;
    update((state) => {
      const server = state.servers.find((entry) => entry.token === token);
      if (server) server.token = "";
    });
    if (single.token() === token) single.clearToken();
    emit();
  }

  return { getSnapshot, subscribe, switchTo, signedIn, takeRename, identify, signOut, refused };
}

export type ServerStore = ReturnType<typeof createServerStore>;

export const serverStore = createServerStore();
