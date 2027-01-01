import { describe, expect, it } from "vitest";

import { MemoryStorage } from "../test-helpers";
import { createUnsentStore, placeUnsent, unsentKey, type UnsentMessage } from "./unsentStore";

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
  after,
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

describe("placeUnsent", () => {
  it("puts each message before the first turn that began after it was sent", () => {
    const places = placeUnsent([2, null, 9], [message("a", "x", 5), message("b", "y", 12), message("c", "z", null)]);
    expect(places.get(2)?.map((entry) => entry.id)).toEqual(["a"]);
    expect(places.get(3)?.map((entry) => entry.id)).toEqual(["b", "c"]);
  });
});
