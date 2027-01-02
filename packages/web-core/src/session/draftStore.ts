// Unsent composer text, kept on this device per session so leaving a session does not lose it.
// One localStorage key per session holds `{ t, v }` (time written, text), with `r` set where the
// text is one an agent handed back. Every storage call is guarded: a full, blocked or corrupt store
// degrades to no persistence and never throws.

import { browserStorage } from "../storedFlag";
import { DRAFT_PREFIX as PREFIX, storageScope } from "./storageScope";

export const DRAFT_MAX_COUNT = 50;
export const DRAFT_MAX_AGE_MS = 30 * 24 * 60 * 60 * 1000;
// Characters of keys and values together.
const DRAFT_MAX_SIZE = 1_000_000;
// The quota and the main thread are worth more than one huge paste.
export const DRAFT_MAX_TEXT = 200_000;
const PRUNE_INTERVAL_MS = 10 * 60 * 1000;
const IDLE_FALLBACK_MS = 2_000;

export type StorageLike = Pick<Storage, "getItem" | "setItem" | "removeItem" | "key" | "length">;

export interface DraftStoreOptions {
  storage?: () => StorageLike | null;
  now?: () => number;
  // Runs the pruning off the main path.
  idle?: (run: () => void) => void;
}

export function whenIdle(run: () => void): void {
  if (typeof window === "undefined") return;
  // Safari has no requestIdleCallback.
  if (typeof window.requestIdleCallback === "function") window.requestIdleCallback(run, { timeout: 10_000 });
  else setTimeout(run, IDLE_FALLBACK_MS);
}

function parse(raw: string | null): { t: number; v: string; r: boolean } | null {
  if (raw === null) return null;
  try {
    const value: unknown = JSON.parse(raw);
    if (typeof value !== "object" || value === null) return null;
    const { t, v, r } = value as { t?: unknown; v?: unknown; r?: unknown };
    return typeof t === "number" && Number.isFinite(t) && typeof v === "string" ? { t, v, r: r === true } : null;
  } catch {
    return null;
  }
}

// The key carries the name of the server at `host`, so two servers never mix.
export function draftKey(host: string, sessionId: string): string {
  return `${PREFIX}${encodeURIComponent(storageScope(host))}/${encodeURIComponent(sessionId)}`;
}

// Keeps what is under `prefix` within the drafts' bounds: drops what is too old or unreadable
// (`writtenAt` null), then all but the newest within the count and size. Other keys stay.
export function pruneStored(store: StorageLike, prefix: string, now: number, writtenAt: (raw: string | null) => number | null): void {
  const kept: { key: string; t: number; size: number }[] = [];
  const doomed: string[] = [];
  for (let index = 0; index < store.length; index += 1) {
    const key = store.key(index);
    if (key === null || !key.startsWith(prefix)) continue;
    const raw = store.getItem(key);
    const t = writtenAt(raw);
    if (t === null || now - t > DRAFT_MAX_AGE_MS) doomed.push(key);
    else kept.push({ key, t, size: key.length + (raw?.length ?? 0) });
  }
  kept.sort((a, b) => b.t - a.t);
  let total = 0;
  kept.forEach((entry, rank) => {
    total += entry.size;
    if (rank >= DRAFT_MAX_COUNT || total > DRAFT_MAX_SIZE) doomed.push(entry.key);
  });
  for (const key of doomed) store.removeItem(key);
}

export function createDraftStore({ storage = browserStorage, now = Date.now, idle = whenIdle }: DraftStoreOptions = {}) {
  let lastPrune = Number.NEGATIVE_INFINITY;
  // Sessions that no longer exist: a field still open on one must not write its text back as it unmounts.
  const forgotten = new Set<string>();

  function guarded<T>(fallback: T, run: (store: StorageLike) => T): T {
    try {
      const store = storage();
      return store ? run(store) : fallback;
    } catch {
      return fallback;
    }
  }

  function clear(host: string, sessionId: string): void {
    guarded(undefined, (store) => store.removeItem(draftKey(host, sessionId)));
  }

  function prune(): void {
    guarded(undefined, (store) => pruneStored(store, PREFIX, now(), (raw) => parse(raw)?.t ?? null));
  }

  // A write schedules at most one pruning per interval, so the scan never runs per keystroke.
  function schedulePrune(): void {
    const time = now();
    if (time - lastPrune < PRUNE_INTERVAL_MS) return;
    lastPrune = time;
    idle(prune);
  }

  function entry(host: string, sessionId: string): { v: string; r: boolean } | null {
    return guarded(null, (store) => {
      const key = draftKey(host, sessionId);
      const raw = store.getItem(key);
      if (raw === null) return null;
      const stored = parse(raw);
      if (!stored || now() - stored.t > DRAFT_MAX_AGE_MS) {
        store.removeItem(key);
        return null;
      }
      return stored;
    });
  }

  function read(host: string, sessionId: string): string {
    return entry(host, sessionId)?.v ?? "";
  }

  // The stored text only if an agent handed it back, for a field that keeps no drafts of its own.
  function readReturned(host: string, sessionId: string): string {
    const stored = entry(host, sessionId);
    return stored?.r ? stored.v : "";
  }

  function clearReturned(host: string, sessionId: string): void {
    if (entry(host, sessionId)?.r) clear(host, sessionId);
  }

  function write(host: string, sessionId: string, text: string, returned = false): void {
    if (forgotten.has(draftKey(host, sessionId))) return;
    if (text === "" || text.length > DRAFT_MAX_TEXT) {
      // An older, shorter text would otherwise come back in place of this one.
      clear(host, sessionId);
      return;
    }
    const stored = JSON.stringify({ t: now(), v: text, ...(returned && { r: true }) });
    guarded(undefined, (store) => store.setItem(draftKey(host, sessionId), stored));
    schedulePrune();
  }

  // Stores `text` unless newer text is stored, which returns false.
  function restore(host: string, sessionId: string, text: string, returned = false): boolean {
    if (read(host, sessionId) !== "") return false;
    write(host, sessionId, text, returned);
    return true;
  }

  // The session is gone, deleted here or unknown to the backend: its text goes and no writer brings it back.
  function forget(host: string, sessionId: string): void {
    forgotten.add(draftKey(host, sessionId));
    clear(host, sessionId);
  }

  return { read, readReturned, write, clear, clearReturned, restore, forget, prune };
}

export type DraftStore = ReturnType<typeof createDraftStore>;

export const draftStore: DraftStore = createDraftStore();
