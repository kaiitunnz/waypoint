// Unsent composer text, kept on this device per session so leaving a session does not lose it.
// One localStorage key per session holds `{ t, v }` (time written, text). Every storage call
// is guarded: a full, blocked or corrupt store degrades to no persistence and never throws.

import { browserStorage } from "../storedFlag";

const PREFIX = "waypoint.draft/";

export const DRAFT_PAUSE_MS = 500;
export const DRAFT_MAX_COUNT = 50;
export const DRAFT_MAX_AGE_MS = 30 * 24 * 60 * 60 * 1000;
// Characters of keys and values together.
export const DRAFT_MAX_SIZE = 1_000_000;
// A longer text is not kept; the quota and the main thread are worth more than one huge paste.
export const DRAFT_MAX_TEXT = 200_000;
const PRUNE_INTERVAL_MS = 10 * 60 * 1000;
const IDLE_FALLBACK_MS = 2_000;

type StorageLike = Pick<Storage, "getItem" | "setItem" | "removeItem" | "key" | "length">;

export interface DraftStoreOptions {
  storage?: () => StorageLike | null;
  now?: () => number;
  // Runs the pruning off the main path.
  idle?: (run: () => void) => void;
}

function whenIdle(run: () => void): void {
  if (typeof window === "undefined") return;
  // Safari has no requestIdleCallback.
  if (typeof window.requestIdleCallback === "function") window.requestIdleCallback(run, { timeout: 10_000 });
  else setTimeout(run, IDLE_FALLBACK_MS);
}

function parse(raw: string | null): { t: number; v: string } | null {
  if (raw === null) return null;
  try {
    const value: unknown = JSON.parse(raw);
    if (typeof value !== "object" || value === null) return null;
    const { t, v } = value as { t?: unknown; v?: unknown };
    return typeof t === "number" && Number.isFinite(t) && typeof v === "string" ? { t, v } : null;
  } catch {
    return null;
  }
}

// The key carries the backend's host, so two backends never mix.
export function draftKey(host: string, sessionId: string): string {
  return `${PREFIX}${encodeURIComponent(host)}/${encodeURIComponent(sessionId)}`;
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

  // Drops what is too old, then keeps the newest within the count and size bounds. Foreign or
  // unreadable entries under the prefix go too.
  function prune(): void {
    guarded(undefined, (store) => {
      const kept: { key: string; t: number; size: number }[] = [];
      const doomed: string[] = [];
      for (let index = 0; index < store.length; index += 1) {
        const key = store.key(index);
        if (key === null || !key.startsWith(PREFIX)) continue;
        const raw = store.getItem(key);
        const entry = parse(raw);
        if (!entry || now() - entry.t > DRAFT_MAX_AGE_MS) doomed.push(key);
        else kept.push({ key, t: entry.t, size: key.length + (raw?.length ?? 0) });
      }
      kept.sort((a, b) => b.t - a.t);
      let total = 0;
      kept.forEach((entry, rank) => {
        total += entry.size;
        if (rank >= DRAFT_MAX_COUNT || total > DRAFT_MAX_SIZE) doomed.push(entry.key);
      });
      for (const key of doomed) store.removeItem(key);
    });
  }

  // A write schedules at most one pruning per interval, so the scan never runs per keystroke.
  function schedulePrune(): void {
    const time = now();
    if (time - lastPrune < PRUNE_INTERVAL_MS) return;
    lastPrune = time;
    idle(prune);
  }

  function read(host: string, sessionId: string): string {
    return guarded("", (store) => {
      const key = draftKey(host, sessionId);
      const raw = store.getItem(key);
      if (raw === null) return "";
      const entry = parse(raw);
      if (!entry || now() - entry.t > DRAFT_MAX_AGE_MS) {
        store.removeItem(key);
        return "";
      }
      return entry.v;
    });
  }

  function write(host: string, sessionId: string, text: string): void {
    if (forgotten.has(draftKey(host, sessionId))) return;
    if (text === "" || text.length > DRAFT_MAX_TEXT) {
      // An older, shorter text would otherwise come back in place of this one.
      clear(host, sessionId);
      return;
    }
    guarded(undefined, (store) => store.setItem(draftKey(host, sessionId), JSON.stringify({ t: now(), v: text })));
    schedulePrune();
  }

  // For a send that failed after the person left: keeps the text unless newer text is stored.
  function restore(host: string, sessionId: string, text: string): void {
    if (read(host, sessionId) === "") write(host, sessionId, text);
  }

  // The session is gone, deleted here or unknown to the backend: its text goes and no writer brings it back.
  function forget(host: string, sessionId: string): void {
    forgotten.add(draftKey(host, sessionId));
    clear(host, sessionId);
  }

  return { read, write, clear, restore, forget, prune };
}

export type DraftStore = ReturnType<typeof createDraftStore>;

export const draftStore: DraftStore = createDraftStore();

export interface DraftTimers {
  set: (run: () => void, ms: number) => unknown;
  clear: (handle: unknown) => void;
}

const windowTimers: DraftTimers = {
  set: (run, ms) => setTimeout(run, ms),
  clear: (handle) => clearTimeout(handle as ReturnType<typeof setTimeout>),
};

// One open field's text over the store. `set` records every change and only arms a timer; the
// store is written after a pause, once, and at once when the text is empty. The timer writes
// the latest text, never one it captured, so a late timer cannot bring back a text that was sent.
// A text the store already holds, such as the one the field opened with, is never written again.
export class DraftWriter {
  private text: string;
  // What the store holds, as far as this writer knows.
  private written: string;
  private timer: unknown = null;
  // The text of a send in flight, which is not stored while it is out.
  private sending: string | null = null;
  // The text a send held, once it has ended and until the field's own text is reported again: the
  // field may not have caught up with what the send did to it, so a flush must not store it.
  private ended: string | null = null;
  private disposed = false;

  constructor(
    private readonly store: DraftStore,
    private readonly host: string,
    private readonly sessionId: string,
    // The text the field opened with, which the store holds already.
    initial: string,
    private readonly pauseMs = DRAFT_PAUSE_MS,
    private readonly timers: DraftTimers = windowTimers,
  ) {
    this.text = initial;
    this.written = initial;
  }

  set(text: string): void {
    if (this.disposed) return;
    this.text = text;
    this.ended = null;
    this.schedule();
  }

  // A send has started: the stored text goes at once, and that text is not stored again while the
  // send is out, so a reload during it does not bring it back. Other text, such as what is typed
  // meanwhile, is stored as usual.
  hold(): void {
    if (this.disposed) return;
    this.sending = this.text;
    this.ended = null;
    this.cancel();
    this.store.clear(this.host, this.sessionId);
    this.written = "";
  }

  // The send has ended. Text still in the field, because the send failed or only queued it, is stored again
  // after the pause.
  release(): void {
    if (this.disposed) return;
    this.ended = this.sending;
    this.sending = null;
    this.schedule();
  }

  // Leaving the session or the page: whatever the field holds is stored now.
  flush(): void {
    this.cancel();
    if (this.text !== this.ended) this.commit();
  }

  dispose(): void {
    this.flush();
    this.disposed = true;
  }

  private schedule(): void {
    this.cancel();
    if (!this.pending()) return;
    if (this.text === "") {
      this.commit();
      return;
    }
    this.timer = this.timers.set(() => {
      this.timer = null;
      this.ended = null;
      this.commit();
    }, this.pauseMs);
  }

  private pending(): boolean {
    return !this.disposed && this.text !== this.written && this.text !== this.sending;
  }

  private commit(): void {
    if (!this.pending()) return;
    this.store.write(this.host, this.sessionId, this.text);
    this.written = this.text;
  }

  private cancel(): void {
    if (this.timer === null) return;
    this.timers.clear(this.timer);
    this.timer = null;
  }
}
