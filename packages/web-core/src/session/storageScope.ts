// Unsent text is filed under its server, so a server that moves to another address keeps it. The
// servers this device keeps say which address is whose; an address none of them has is its own name.

import { sameOrigin } from "../backendAddress";
import { browserStorage } from "../storedFlag";
import type { StorageLike } from "./draftStore";

export const DRAFT_PREFIX = "waypoint.draft/";
export const UNSENT_PREFIX = "waypoint.unsent/";

export interface FiledServer {
  // The device's key of the server, under which text is filed until the server has said its id.
  key: string;
  // What its text is filed under.
  ref: string;
  // The addresses this page reaches it at.
  urls: string[];
}

const scopes = new Map<string, string>();

const origin = (url: string): string => {
  try {
    return new URL(url).origin;
  } catch {
    return url;
  }
};

// What the text of the server at `host` is filed under.
export function storageScope(host: string): string {
  return scopes.get(origin(host)) ?? host;
}

interface Stored {
  t: number;
  v: unknown;
}

const parsed = (raw: string | null): Stored | null => {
  if (raw === null) return null;
  try {
    const value = JSON.parse(raw) as Partial<Stored> | null;
    return typeof value?.t === "number" ? { t: value.t, v: value.v } : null;
  } catch {
    return null;
  }
};

// What one name holds once another's text joins it: every unsent message of both, each once, or
// the newer of two drafts.
function joined(held: string | null, moving: string): string {
  const [kept, added] = [parsed(held), parsed(moving)];
  if (!kept) return moving;
  if (!added) return held ?? moving;
  if (Array.isArray(kept.v) && Array.isArray(added.v)) {
    const messages = new Map<unknown, { at?: number }>();
    for (const message of [...added.v, ...kept.v] as { id?: unknown; at?: number }[]) messages.set(message.id, message);
    const v = [...messages.values()].sort((a, b) => (a.at ?? 0) - (b.at ?? 0));
    return JSON.stringify({ t: Math.max(kept.t, added.t), v });
  }
  return added.t > kept.t ? moving : (held ?? moving);
}

const decoded = (part: string): string => {
  try {
    return decodeURIComponent(part);
  } catch {
    return part;
  }
};

// Moves one stored text to its server's name. A write that fails leaves it where it is.
function move(store: StorageLike, from: string, to: string): void {
  try {
    const moving = store.getItem(from);
    if (moving === null) return;
    const held = store.getItem(to);
    const next = joined(held, moving);
    if (next !== held) store.setItem(to, next);
    store.removeItem(from);
  } catch {
    return;
  }
}

// Learns which address is whose server, and moves the text filed under an address, or under the key
// of a server that has since said its id, to the server's name.
export function fileByServer(servers: readonly FiledServer[], storage: () => StorageLike | null = browserStorage): void {
  scopes.clear();
  for (const server of servers) {
    for (const url of server.urls) scopes.set(origin(url), server.ref);
  }
  let store: StorageLike | null;
  const moves: [string, string][] = [];
  try {
    store = storage();
    if (!store) return;
    for (let index = 0; index < store.length; index += 1) {
      const key = store.key(index);
      const prefix = [DRAFT_PREFIX, UNSENT_PREFIX].find((candidate) => key?.startsWith(candidate));
      if (!key || !prefix) continue;
      const rest = key.slice(prefix.length);
      const slash = rest.indexOf("/");
      if (slash < 0) continue;
      const scope = decoded(rest.slice(0, slash));
      const server = servers.find((entry) => entry.key === scope || entry.urls.some((url) => sameOrigin(scope, url)));
      if (server && server.ref !== scope) moves.push([key, `${prefix}${encodeURIComponent(server.ref)}${rest.slice(slash)}`]);
    }
  } catch {
    return;
  }
  for (const [from, to] of moves) move(store, from, to);
}
