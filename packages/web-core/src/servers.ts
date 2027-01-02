"use client";

// The servers saved on this device, each with its own sign-in. The list is shared by every tab;
// which one a tab shows, at what address and with which sign-in there, and which servers its lists
// leave out, is the tab's own.

import { sameOrigin } from "./backendAddress";
import { describeHost } from "./hostPicker";
import { forgetRecentHost, readRecentHosts, writeRecentHost, type RecentHost } from "./recentHosts";
import { fileByServer, refileText, type FiledServer } from "./session/storageScope";
import { clearSessionHistory } from "./sessionHistory";
import { clearToken, readSavedHost, readToken, writeHost, writeToken } from "./store";
import { browserStorage, readItem, windowStorage, writeItem } from "./storedFlag";
import type { ServerInfo } from "./types";

const SERVERS_KEY = "waypoint.servers";
const TAB_KEY = "waypoint.server";

export interface SavedServer {
  // Identifies the entry on this device; it never changes.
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
  // The one a new tab opens on, and the ones its lists leave out.
  last: string | null;
  hidden: string[];
  // The token last written to or taken from `waypoint.token`, which is never taken in again.
  mirrored: string;
}

interface Tab {
  key: string;
  url: string;
  // The sign-in at `url`: the server's own while it is at that address.
  token: string;
  hidden: string[];
}

export interface ServersSnapshot {
  servers: SavedServer[];
  // The server this tab shows; null with none, or once it is gone.
  current: SavedServer | null;
  // The address this tab reaches it at, kept until the tab itself changes it; "" with none.
  host: string;
  token: string;
  // The server this tab showed has left the list, and no other is signed in.
  gone: boolean;
  // The entries the tab's lists leave out, never every one of them. One added since is listed.
  hidden: readonly string[];
}

// The keys of a single sign-in: `waypoint.host` and `waypoint.token`.
export interface SingleSignIn {
  host: () => string;
  token: () => string;
  write: (host: string, token: string) => void;
  clearToken: () => void;
}

// What links and stored text name a server by: its own id, or this device's key for one too old to
// say it.
export const serverRef = (server: Pick<SavedServer, "id" | "key">): string => server.id ?? server.key;

// The saved server a link or a stored name means; null for one this device has no sign-in for.
export function findServer<T extends Pick<SavedServer, "id" | "key">>(servers: readonly T[], ref: string): T | null {
  return servers.find((server) => server.id === ref) ?? servers.find((server) => server.key === ref) ?? null;
}

export interface ServerStoreOptions {
  local?: () => Storage | null;
  session?: () => Storage | null;
  single?: SingleSignIn;
  now?: () => number;
  newKey?: () => string;
  recents?: () => RecentHost[];
  remember?: (entry: { url: string; name: string }) => void;
  unremember?: (url: string) => void;
  // Drops what is cached for an address, once it may be another server's or is signed out of.
  forget?: (url: string) => void;
  // Files stored text under the servers' names, as the list or an address changes.
  file?: (servers: FiledServer[]) => void;
  // Hands on the text of an entry that leaves the list.
  refile?: (from: string, to: string) => void;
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

const empty = (): State => ({ v: 1, servers: [], last: null, hidden: [], mirrored: "" });

const parseKeys = (value: unknown): string[] => (Array.isArray(value) ? value.filter((key) => typeof key === "string") : []);

// The hidden entries that still count: those listed, unless they would leave no server shown.
function stillHidden(hidden: readonly string[], servers: readonly SavedServer[]): string[] {
  const listed = hidden.filter((key) => servers.some((server) => server.key === key));
  return listed.length < servers.length ? listed : [];
}

// The server used last of those signed in.
export const lastSignedIn = (servers: readonly SavedServer[]): SavedServer | null =>
  servers.filter((server) => server.token).sort((a, b) => b.lastUsedAt - a.lastUsedAt)[0] ?? null;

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
    const { servers, last, hidden, mirrored } = value as Record<string, unknown>;
    const parsed = (Array.isArray(servers) ? servers : []).map(parseServer).filter((server) => server !== null);
    return {
      v: 1,
      servers: parsed.filter((server, index) => parsed.findIndex((other) => other.key === server.key) === index),
      last: typeof last === "string" ? last : null,
      hidden: parseKeys(hidden),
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
    const { key, url, token, hidden } = value as Record<string, unknown>;
    if (typeof key !== "string" || typeof url !== "string") return null;
    return { key, url, token: typeof token === "string" ? token : "", hidden: parseKeys(hidden) };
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
  unremember = forgetRecentHost,
  forget = clearSessionHistory,
  file = fileByServer,
  refile = refileText,
}: ServerStoreOptions = {}) {
  const listeners = new Set<() => void>();
  // Held in memory only where storage fails.
  let unsaved: string | null = null;
  let unsavedTab: string | null = null;
  let adopted = false;
  let cached: { signature: string; snapshot: ServersSnapshot } | null = null;
  // Names asked for, by the sign-in to give them with, until the server has them.
  const renames = new Map<string, string>();

  const emit = () => {
    for (const listener of listeners) listener();
  };

  const readRaw = () => unsaved ?? readItem(local(), SERVERS_KEY);

  // Every change starts from what is stored now, so a tab that has slept undoes nothing.
  function update<T>(change: (state: State) => T): T {
    const state = parseState(readRaw());
    const before = JSON.stringify(state);
    const result = change(state);
    const after = JSON.stringify(state);
    if (after !== before) unsaved = writeItem(local(), SERVERS_KEY, after) ? null : after;
    return result;
  }

  // Text under the key of an entry without an id goes to the entry that takes its place; a server with
  // an id keeps its text under the id, for the next sign-in.
  function handOn(leaving: readonly SavedServer[], to: SavedServer): void {
    for (const server of leaving) {
      if (server.key !== to.key && server.id === null) refile(serverRef(server), serverRef(to));
    }
  }

  const readTab = () => parseTab(unsavedTab ?? readItem(session(), TAB_KEY));

  function writeTab(tab: Tab): void {
    const raw = JSON.stringify(tab);
    unsavedTab = writeItem(session(), TAB_KEY, raw) ? null : raw;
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

  // Takes in the sign-in v1 and older builds keep under `waypoint.host` and `waypoint.token`, once
  // per page load. A token an entry holds is skipped, so a half-written pair from another tab cannot
  // file one server's token under another's address.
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
    // A new tab starts on the last server used, then keeps its own.
    if (!tab) {
      const last = state.servers.find((server) => server.key === state.last);
      if (last) {
        tab = { key: last.key, url: last.url, token: last.token, hidden: state.hidden };
        writeTab(tab);
      }
    }
    let current = state.servers.find((server) => server.key === tab?.key) ?? null;
    // A tab whose server has left the list takes the one used last of those signed in.
    if (tab && !current) {
      current = lastSignedIn(state.servers);
      if (current) {
        tab = { key: current.key, url: current.url, token: current.token, hidden: tab.hidden };
        writeTab(tab);
      }
    }
    // A tab left on an address its server has moved from keeps the sign-in it had there: one made
    // at the new address never goes to the old.
    if (tab && current && sameOrigin(current.url, tab.url) && current.token !== tab.token) {
      tab = { ...tab, token: current.token };
      writeTab(tab);
    }
    const signature = `${raw}\n${JSON.stringify(tab)}`;
    if (cached?.signature === signature) return cached.snapshot;
    // Before anything reads stored text for a server the list names.
    file(
      state.servers.map((server) => ({
        key: server.key,
        ref: serverRef(server),
        urls: tab?.key === server.key ? [server.url, tab.url] : [server.url],
      })),
    );
    const snapshot: ServersSnapshot = {
      servers: state.servers,
      current,
      host: tab?.url ?? "",
      token: tab && current ? tab.token : "",
      gone: tab !== null && current === null,
      hidden: stillHidden(tab?.hidden ?? [], state.servers),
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

  // Shows `key` in this tab, with `hidden` giving what its lists then leave out.
  function show(key: string, hidden: (state: State, before: string[]) => string[]): void {
    const before = readTab()?.hidden ?? [];
    const shown = update((state) => {
      const server = state.servers.find((entry) => entry.key === key);
      if (!server) return null;
      server.lastUsedAt = now();
      state.last = key;
      state.hidden = stillHidden(hidden(state, before), state.servers);
      return { key, url: server.url, token: server.token, hidden: state.hidden };
    });
    if (!shown) return;
    writeTab(shown);
    mirror();
    emit();
  }

  function switchTo(key: string): void {
    adopt();
    show(key, (_, before) => before);
  }

  // Lists one server alone, and shows it in this tab.
  function showOnly(key: string): void {
    adopt();
    show(key, (state) => state.servers.filter((server) => server.key !== key).map((server) => server.key));
  }

  function hide(next: (servers: readonly SavedServer[], before: string[]) => string[]): void {
    adopt();
    const tab = readTab();
    const hidden = update((state) => {
      const before = stillHidden(tab?.hidden ?? state.hidden, state.servers);
      state.hidden = next(state.servers, before);
      return state.hidden;
    });
    if (tab) writeTab({ ...tab, hidden });
    emit();
  }

  // Lists a server or leaves it out. The last one listed stays.
  function setListed(key: string, listed: boolean): void {
    hide((servers, before) => {
      const rest = before.filter((entry) => entry !== key);
      return listed || rest.length + 1 >= servers.length ? rest : [...rest, key];
    });
  }

  const listAll = (): void => hide(() => []);

  // Records a sign-in and shows the server in this tab. One server id is one entry, and an address
  // belongs to the server last signed in to there. `name` names a server too old to say its own;
  // `typed` is the name the person entered.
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
    // `typed` is given to the server after the sign-in; one too old to keep a name takes it on this
    // device only.
    if (typed && typed !== info?.name) renames.set(token, typed);
    const { server, stayed, hidden } = update((state) => {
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
      handOn(state.servers.filter(replaced), server);
      kept.splice(place < 0 ? kept.length : place, 0, server);
      state.servers = kept;
      state.last = server.key;
      state.hidden = stillHidden((readTab()?.hidden ?? state.hidden).filter((key) => key !== server.key), state.servers);
      return { server, stayed: known !== undefined && sameOrigin(known.url, url), hidden: state.hidden };
    });
    if (!stayed) forget(url);
    remember({ url, name: server.name });
    writeTab({ key: server.key, url, token, hidden });
    mirror();
    emit();
    return server;
  }

  // Takes the server `key` to another address, with the sign-in that holds there. Another entry at
  // that address leaves the list, as at a sign-in. Where the move mounts this tab afresh, the name
  // `typed` is held for the new tree to give the server, and the answer is true.
  function move(key: string, url: string, token: string, typed = ""): boolean {
    adopt();
    const tab = readTab();
    const moved = update((state) => {
      const server = state.servers.find((entry) => entry.key === key);
      if (!server) return null;
      const from = server.url;
      const replaced = state.servers.filter((entry) => entry !== server && sameOrigin(entry.url, url));
      handOn(replaced, server);
      state.servers = state.servers.filter((entry) => !replaced.includes(entry));
      server.url = url;
      server.token = token;
      if (!state.servers.some((entry) => entry.key === state.last)) state.last = key;
      return { from, name: server.name, replaced: replaced.map((entry) => entry.key) };
    });
    if (!moved) return false;
    forget(url);
    unremember(moved.from);
    remember({ url, name: moved.name });
    // A tab showing the server, or the entry it replaced, follows it.
    const follows = tab !== null && (tab.key === key || moved.replaced.includes(tab.key));
    const held = typed !== "" && follows && (tab.key !== key || tab.url !== url);
    if (follows) writeTab({ key, url, token, hidden: tab.hidden });
    if (held) renames.set(token, typed);
    mirror();
    emit();
    return held;
  }

  // Names a server on this device alone, for one too old to keep a name.
  function renameLocally(key: string, name: string): void {
    update((state) => {
      const server = state.servers.find((entry) => entry.key === key);
      if (server) server.name = name;
    });
    emit();
  }

  // The name to give the server signed in with `token`, answered once. `info` is what it says of
  // itself: null from one too old to keep a name, which is named on this device alone, and
  // undefined where it could not be read.
  function takeRename(token: string, info: ServerInfo | null | undefined): string | null {
    const name = renames.get(token) ?? null;
    renames.delete(token);
    return info === null || info?.name === name ? null : name;
  }

  // Records what the server signed in with `token` says of itself.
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
      handOn(same.filter((entry) => entry !== server), server);
      state.servers = state.servers.filter((entry) => entry === server || !same.includes(entry));
      if (!state.servers.some((entry) => entry.key === state.last)) state.last = server.key;
    });
    emit();
  }

  // Signs out on this device: the server leaves the list and stays an ordinary recent host. Returns
  // the sign-in to end on the server too.
  function signOut(key: string): { url: string; token: string } | null {
    const signedOut = update((state) => {
      const server = state.servers.find((entry) => entry.key === key);
      if (!server) return null;
      const wasLast = state.last === key;
      state.servers = state.servers.filter((entry) => entry !== server);
      if (wasLast) state.last = lastSignedIn(state.servers)?.key ?? null;
      state.hidden = stillHidden(state.hidden, state.servers);
      return { server, wasLast };
    });
    if (!signedOut) return null;
    const { server, wasLast } = signedOut;
    // Without an id the next sign-in makes a new entry, which finds the text under the address.
    if (server.id === null) refile(server.key, server.url);
    if (server.token && single.token() === server.token) single.clearToken();
    if (wasLast) mirror();
    remember({ url: server.url, name: server.name });
    forget(server.url);
    emit();
    return { url: server.url, token: server.token };
  }

  // A server refused the sign-in `token` at `url`. Only what holds that token for that address is
  // signed out, so a late answer, or one from whatever has taken an address a server moved from,
  // signs nothing else out.
  function refused(token: string, url: string): void {
    if (!token) return;
    const holds = (entry: { url: string; token: string }) => entry.token === token && sameOrigin(entry.url, url);
    update((state) => {
      const server = state.servers.find(holds);
      if (server) server.token = "";
    });
    const tab = readTab();
    if (tab && holds(tab)) writeTab({ ...tab, token: "" });
    if (holds({ url: single.host(), token: single.token() })) single.clearToken();
    emit();
  }

  return { getSnapshot, subscribe, switchTo, showOnly, setListed, listAll, signedIn, move, renameLocally, takeRename, identify, signOut, refused };
}

export type ServerStore = ReturnType<typeof createServerStore>;

export const serverStore = createServerStore();
