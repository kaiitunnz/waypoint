import { describe, expect, it } from "vitest";

import { MemoryStorage } from "../test-helpers";
import { DRAFT_MAX_AGE_MS, DRAFT_MAX_TEXT } from "./draftStore";
import { arrivedIds, createUnsentStore, newMessageId, placeUnsent, unsentKey, type UnsentMessage } from "./unsentStore";

const HOST = "http://127.0.0.1:8797";

function setup() {
  const storage = new MemoryStorage();
  const open = () => createUnsentStore({ storage: () => storage, now: () => 1_000, idle: () => {} });
  return { storage, open, store: open() };
}

const message = (id: string, text = "run the tests", after: number | null = 5): UnsentMessage => ({
  id,
  text,
  shell: false,
  at: 1_000,
  afterId: after,
  afterSequence: after,
  files: 0,
});
const ids = (list: readonly UnsentMessage[]) => list.map((entry) => entry.id);

describe("unsent store", () => {
  it("hides a message in flight and shows it once kept", () => {
    const { store } = setup();
    store.begin(HOST, "s", message("a"));
    expect(store.list(HOST, "s")).toEqual([]);
    store.keep(HOST, "s", "a");
    expect(ids(store.list(HOST, "s"))).toEqual(["a"]);
    expect(store.list(HOST, "s")).toBe(store.list(HOST, "s"));
  });

  it("shows one left in flight after a reload", () => {
    const { store, open } = setup();
    store.begin(HOST, "s", message("a"));
    expect(ids(open().list(HOST, "s"))).toEqual(["a"]);
  });

  it("drops what the transcript confirms by id, not what is in flight", () => {
    const { store } = setup();
    store.begin(HOST, "s", message("a"));
    store.begin(HOST, "s", message("b"));
    store.keep(HOST, "s", "a");
    store.confirm(HOST, "s", ["a", "b"]);
    store.keep(HOST, "s", "b");
    expect(ids(store.list(HOST, "s"))).toEqual(["b"]);
  });

  it("lets one resend run at a time", () => {
    const { store } = setup();
    store.begin(HOST, "s", message("a"));
    store.keep(HOST, "s", "a");
    expect(store.resend(HOST, "s", "a")).toBe(true);
    expect(store.resend(HOST, "s", "a")).toBe(false);
    expect(store.list(HOST, "s")).toEqual([]);
  });

  it("stores no files and no message without text", () => {
    const { store, storage, open } = setup();
    const attachments = [{ id: "f" }] as unknown as UnsentMessage["attachments"];
    store.begin(HOST, "s", { ...message("a"), files: 1, attachments });
    store.begin(HOST, "s", { ...message("b", ""), files: 1 });
    expect(storage.getItem(unsentKey(HOST, "s"))).not.toContain("attachments");
    expect(ids(open().list(HOST, "s"))).toEqual(["a"]);
  });

  it("forgets a deleted session for good", () => {
    const { store, storage } = setup();
    store.begin(HOST, "s", message("a"));
    store.forget(HOST, "s");
    store.keep(HOST, "s", "a");
    expect(store.list(HOST, "s")).toEqual([]);
    expect(storage.getItem(unsentKey(HOST, "s"))).toBeNull();
  });
});

describe("what the store keeps", () => {
  it("forgets one older than a draft is kept", () => {
    const storage = new MemoryStorage();
    let time = 1_000;
    const open = () => createUnsentStore({ storage: () => storage, now: () => time, idle: () => {} });
    open().begin(HOST, "s", message("a"));
    time += DRAFT_MAX_AGE_MS + 1;
    expect(open().list(HOST, "s")).toEqual([]);
  });

  it("stores no over-long text, and holds it for as long as the page lives", () => {
    const { store, open } = setup();
    store.begin(HOST, "s", message("a", "x".repeat(DRAFT_MAX_TEXT + 1)));
    store.keep(HOST, "s", "a");
    expect(ids(store.list(HOST, "s"))).toEqual(["a"]);
    expect(open().list(HOST, "s")).toEqual([]);
  });

  it("holds them where storage refuses", () => {
    const full = () => {
      throw new Error("quota");
    };
    const store = createUnsentStore({ storage: () => ({ ...new MemoryStorage(), getItem: full, setItem: full }) as never, now: () => 1_000, idle: () => {} });
    store.begin(HOST, "s", message("a"));
    store.keep(HOST, "s", "a");
    expect(ids(store.list(HOST, "s"))).toEqual(["a"]);
  });
});

describe("placeUnsent", () => {
  it("puts each message before the first turn that began after it was sent", () => {
    const places = placeUnsent([2, 4, 9], [message("a", "x", 5), message("b", "y", 12), message("c", "z", null)]);
    expect(places.get(2)?.map((entry) => entry.id)).toEqual(["a"]);
    expect(places.get(3)?.map((entry) => entry.id)).toEqual(["b", "c"]);
  });
});

describe("what the events say", () => {
  const event = (id: number | undefined, kind: "user_input" | "system_note", client_id?: unknown) => ({
    id,
    sequence: id ?? 0,
    kind,
    metadata: client_id === undefined ? {} : { client_id },
  });
  const note = (sequence: number, metadata: Record<string, unknown>) => ({ id: sequence, sequence, kind: "system_note" as const, metadata });

  it("takes the ids of the human's messages only", () => {
    const events = [event(1, "user_input", "a"), event(2, "system_note", "b"), event(3, "user_input"), event(4, "user_input", 7)];
    expect(arrivedIds(events)).toEqual(["a"]);
  });

  it("leaves out a record the agent never took", () => {
    const events = [event(1, "user_input", "a"), note(2, { not_delivered: 1 }), event(3, "user_input", "b"), note(4, { user_shell_refused: 3 }), event(5, "user_input", "c")];
    expect(arrivedIds(events)).toEqual(["c"]);
  });

  // The first send is answered with an error after its record, the text goes back with Retry, and
  // the Retry gets no answer.
  it("keeps a retried message whose first record was never delivered", () => {
    const { store } = setup();
    store.begin(HOST, "s", message("a"));
    store.drop(HOST, "s", "a");
    store.begin(HOST, "s", message("a"));
    store.keep(HOST, "s", "a");
    const first = [event(6, "user_input", "a"), note(7, { not_delivered: 6 })];
    store.confirm(HOST, "s", arrivedIds(first));
    expect(ids(store.list(HOST, "s"))).toEqual(["a"]);
    store.confirm(HOST, "s", arrivedIds([...first, event(8, "user_input", "a")]));
    expect(store.list(HOST, "s")).toEqual([]);
  });

  it("gives every message its own id, short enough for the server", () => {
    const ids = new Set(Array.from({ length: 50 }, newMessageId));
    expect(ids.size).toBe(50);
    for (const id of ids) expect(id.length).toBeLessThanOrEqual(64);
  });
});
