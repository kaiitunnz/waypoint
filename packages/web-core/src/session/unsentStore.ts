// Messages that were sent but not answered, kept on this device per session so a reload does not
// lose them. One localStorage key per session holds `{ t, v }` (time written, messages), within the
// bounds of the drafts; attached files are never stored. A message in flight is held too, unseen:
// which ones are is only this window's to know, so after a reload one shows as not sent until the
// transcript has it. Every storage call is guarded: a blocked or full store keeps them for as long
// as the page lives.

import { serverNow } from "../serverClock";
import { browserStorage } from "../storedFlag";
import type { AttachmentSpec, EventRecord } from "../types";
import { DRAFT_MAX_AGE_MS, DRAFT_MAX_TEXT, pruneStored, whenIdle, type StorageLike } from "./draftStore";
import { refusedMessage } from "./refusedMessage";

const PREFIX = "waypoint.unsent/";
const PRUNE_INTERVAL_MS = 10 * 60 * 1000;

export interface UnsentMessage {
  // Sent with the message and recorded on its event, which is how the transcript confirms it.
  id: string;
  text: string;
  // A `!` command.
  shell: boolean;
  // When it was sent, by the server's clock.
  at: number;
  // The last event on screen as it was sent: it belongs after that one.
  after: number | null;
  // How many files went with it.
  files: number;
  // The files themselves, for as long as this page lives.
  attachments?: AttachmentSpec[];
}

export interface UnsentStoreOptions {
  storage?: () => StorageLike | null;
  now?: () => number;
  idle?: (run: () => void) => void;
}

const NONE: readonly UnsentMessage[] = [];

function parse(raw: string | null): { t: number; v: UnsentMessage[] } | null {
  if (raw === null) return null;
  try {
    const value = JSON.parse(raw) as { t?: unknown; v?: unknown } | null;
    if (typeof value?.t !== "number" || !Array.isArray(value.v)) return null;
    const messages = (value.v as Partial<UnsentMessage>[]).filter(
      (message): message is UnsentMessage =>
        typeof message?.id === "string" && typeof message.text === "string" && typeof message.at === "number",
    );
    return { t: value.t, v: messages };
  } catch {
    return null;
  }
}

// Not `crypto.randomUUID`, which needs a secure origin, and the app is served over plain HTTP too.
export function newMessageId(): string {
  return `m-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

// The messages the events show to have arrived: recorded, with no note that the agent never took
// them. The server records a message before it hands it over.
export function arrivedIds(events: readonly Pick<EventRecord, "kind" | "metadata" | "sequence">[]): string[] {
  const refused = new Set(events.map(refusedMessage));
  return events.flatMap((event) => {
    const id = event.kind === "user_input" ? event.metadata.client_id : undefined;
    return typeof id === "string" && !refused.has(event.sequence) ? [id] : [];
  });
}

// The newest event on screen, which a message sent now belongs after.
export function lastEventId(events: readonly Pick<EventRecord, "id">[]): number | null {
  return events.reduce<number | null>((last, event) => (event.id !== undefined && (last === null || event.id > last) ? event.id : last), null);
}

export function unsentKey(host: string, sessionId: string): string {
  return `${PREFIX}${encodeURIComponent(host)}/${encodeURIComponent(sessionId)}`;
}

export function createUnsentStore({ storage = browserStorage, now = serverNow, idle = whenIdle }: UnsentStoreOptions = {}) {
  // What each session holds, read from storage once and then ahead of it.
  const held = new Map<string, UnsentMessage[]>();
  const shown = new Map<string, readonly UnsentMessage[]>();
  const flying = new Set<string>();
  const forgotten = new Set<string>();
  const listeners = new Set<() => void>();
  let lastPrune = Number.NEGATIVE_INFINITY;

  function guarded<T>(fallback: T, run: (store: StorageLike) => T): T {
    try {
      const store = storage();
      return store ? run(store) : fallback;
    } catch {
      return fallback;
    }
  }

  function read(key: string): UnsentMessage[] {
    const known = held.get(key);
    if (known) return known;
    const stored = guarded(null, (store) => parse(store.getItem(key)));
    const messages = (stored?.v ?? []).filter((message) => now() - message.at <= DRAFT_MAX_AGE_MS);
    held.set(key, messages);
    return messages;
  }

  function write(key: string, messages: UnsentMessage[]): void {
    held.set(key, messages);
    shown.delete(key);
    // Files alone have nothing to come back to, and a huge paste is not worth the quota.
    const kept = messages.filter((message) => message.text !== "" && message.text.length <= DRAFT_MAX_TEXT);
    guarded(undefined, (store) => {
      if (kept.length === 0) return store.removeItem(key);
      store.setItem(key, JSON.stringify({ t: now(), v: kept.map((message) => ({ ...message, attachments: undefined })) }));
    });
    const time = now();
    if (time - lastPrune >= PRUNE_INTERVAL_MS) {
      lastPrune = time;
      idle(() => guarded(undefined, (store) => pruneStored(store, PREFIX, now(), (raw) => parse(raw)?.t ?? null)));
    }
    listeners.forEach((notify) => notify());
  }

  const change = (host: string, sessionId: string, update: (messages: UnsentMessage[]) => UnsentMessage[]) => {
    const key = unsentKey(host, sessionId);
    if (!forgotten.has(key)) write(key, update(read(key)));
  };
  const without = (ids: ReadonlySet<string>) => (messages: UnsentMessage[]) => messages.filter((message) => !ids.has(message.id));

  return {
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => void listeners.delete(listener);
    },
    // Those to show: not in flight, oldest first. The same list until something changes.
    list(host: string, sessionId: string): readonly UnsentMessage[] {
      const key = unsentKey(host, sessionId);
      let visible = shown.get(key);
      if (!visible) {
        const messages = read(key).filter((message) => !flying.has(message.id));
        visible = messages.length > 0 ? messages : NONE;
        shown.set(key, visible);
      }
      return visible;
    },
    // A message as it leaves: held, and in flight.
    begin(host: string, sessionId: string, message: UnsentMessage): void {
      flying.add(message.id);
      change(host, sessionId, (messages) => [...messages, message]);
    },
    // One going out again; false where it is gone or already on its way.
    resend(host: string, sessionId: string, id: string): boolean {
      if (flying.has(id) || !read(unsentKey(host, sessionId)).some((message) => message.id === id)) return false;
      flying.add(id);
      change(host, sessionId, (messages) => messages);
      return true;
    },
    // Its request ended without an answer: it shows as not sent.
    keep(host: string, sessionId: string, id: string): void {
      flying.delete(id);
      change(host, sessionId, (messages) => messages);
    },
    // It went, its text is back in the box, or the person deleted it.
    drop(host: string, sessionId: string, id: string): void {
      flying.delete(id);
      change(host, sessionId, without(new Set([id])));
    },
    // Those the transcript shows have arrived, whatever became of their request.
    confirm(host: string, sessionId: string, ids: Iterable<string>): void {
      const arrived = new Set([...ids].filter((id) => !flying.has(id)));
      if (read(unsentKey(host, sessionId)).some((message) => arrived.has(message.id))) change(host, sessionId, without(arrived));
    },
    // The session is gone: its messages go, and nothing brings them back.
    forget(host: string, sessionId: string): void {
      const key = unsentKey(host, sessionId);
      write(key, []);
      forgotten.add(key);
    },
  };
}

export type UnsentStore = ReturnType<typeof createUnsentStore>;

export const unsentStore: UnsentStore = createUnsentStore();

// Where each message goes: before the first turn that begins after it was sent, by the first event
// id of each (null where a turn has none). The rest, `turns.length`, follow the last.
export function placeUnsent<T extends Pick<UnsentMessage, "after">>(starts: readonly (number | null)[], messages: readonly T[]): Map<number, T[]> {
  const places = new Map<number, T[]>();
  for (const message of messages) {
    const after = message.after;
    const found = after === null ? -1 : starts.findIndex((start) => start !== null && start > after);
    const at = found < 0 ? starts.length : found;
    places.set(at, [...(places.get(at) ?? []), message]);
  }
  return places;
}
