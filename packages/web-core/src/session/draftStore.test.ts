import { describe, expect, it } from "vitest";

import { MemoryStorage } from "../test-helpers";
import { createDraftStore, DRAFT_MAX_AGE_MS, DRAFT_MAX_COUNT, DRAFT_MAX_TEXT, draftKey, type DraftStoreOptions } from "./draftStore";

function setup() {
  const storage = new MemoryStorage();
  const clock = { time: 1_000_000 };
  const idle: (() => void)[] = [];
  const options: DraftStoreOptions = {
    storage: () => storage,
    now: () => clock.time,
    idle: (run) => idle.push(run),
  };
  return { storage, clock, idle, store: createDraftStore(options) };
}

const HOST = "http://127.0.0.1:8797";

describe("draft store", () => {
  it("round-trips a text per session and host", () => {
    const { store } = setup();
    store.write(HOST, "s1", "hello");
    store.write(HOST, "s2", "other");
    store.write("http://other:1", "s1", "elsewhere");
    expect(store.read(HOST, "s1")).toBe("hello");
    expect(store.read(HOST, "s2")).toBe("other");
    expect(store.read("http://other:1", "s1")).toBe("elsewhere");
    expect(store.read(HOST, "s3")).toBe("");
  });

  it("keeps the host in the key, so two backends never mix", () => {
    expect(draftKey("http://a:1", "s1")).not.toBe(draftKey("http://b:1", "s1"));
    expect(draftKey("a/b", "c")).not.toBe(draftKey("a", "b/c"));
  });

  it("clears on an empty text and on demand", () => {
    const { store, storage } = setup();
    store.write(HOST, "s1", "hello");
    store.write(HOST, "s1", "");
    expect(storage.data.size).toBe(0);
    store.write(HOST, "s1", "again");
    store.clear(HOST, "s1");
    expect(store.read(HOST, "s1")).toBe("");
  });

  it("does not keep a text over the cap, and drops the older one it replaces", () => {
    const { store, storage } = setup();
    store.write(HOST, "s1", "short");
    store.write(HOST, "s1", "x".repeat(DRAFT_MAX_TEXT + 1));
    expect(storage.data.size).toBe(0);
    store.write(HOST, "s1", "x".repeat(DRAFT_MAX_TEXT));
    expect(store.read(HOST, "s1")).toHaveLength(DRAFT_MAX_TEXT);
  });

  it("forgets a session: its text goes and no writer or restore brings it back", () => {
    const { store, storage } = setup();
    store.write(HOST, "s1", "hello");
    store.forget(HOST, "s1");
    expect(storage.data.size).toBe(0);
    store.write(HOST, "s1", "late");
    store.restore(HOST, "s1", "failed");
    expect(store.read(HOST, "s1")).toBe("");
    store.write(HOST, "s2", "other");
    expect(store.read(HOST, "s2")).toBe("other");
  });

  it("restores a text only where nothing is stored", () => {
    const { store } = setup();
    expect(store.restore(HOST, "s1", "failed")).toBe(true);
    expect(store.read(HOST, "s1")).toBe("failed");
    store.write(HOST, "s1", "newer");
    expect(store.restore(HOST, "s1", "failed again")).toBe(false);
    expect(store.read(HOST, "s1")).toBe("newer");
  });

  it("drops an unreadable or expired entry on read", () => {
    const { store, storage, clock } = setup();
    storage.data.set(draftKey(HOST, "bad"), "not json");
    storage.data.set(draftKey(HOST, "shape"), JSON.stringify({ t: "x", v: 3 }));
    store.write(HOST, "old", "text");
    clock.time += DRAFT_MAX_AGE_MS + 1;
    expect(store.read(HOST, "bad")).toBe("");
    expect(store.read(HOST, "shape")).toBe("");
    expect(store.read(HOST, "old")).toBe("");
    expect(storage.data.size).toBe(0);
  });

  it("never throws when storage is blocked, full or missing", () => {
    const { store, storage } = setup();
    storage.failing = true;
    expect(() => store.write(HOST, "s1", "hello")).not.toThrow();
    expect(store.read(HOST, "s1")).toBe("");
    expect(() => store.clear(HOST, "s1")).not.toThrow();
    expect(() => store.prune()).not.toThrow();
    const none = createDraftStore({ storage: () => null });
    none.write(HOST, "s1", "hello");
    expect(none.read(HOST, "s1")).toBe("");
    const throwing = createDraftStore({
      storage: () => {
        throw new Error("denied");
      },
    });
    expect(() => throwing.write(HOST, "s1", "hello")).not.toThrow();
  });
});

describe("draft bounds", () => {
  it("drops entries older than 30 days", () => {
    const { store, storage, clock } = setup();
    store.write(HOST, "old", "a");
    clock.time += DRAFT_MAX_AGE_MS - 1000;
    store.write(HOST, "fresh", "b");
    clock.time += 2000;
    store.prune();
    expect([...storage.data.keys()]).toEqual([draftKey(HOST, "fresh")]);
  });

  it("keeps the 50 newest", () => {
    const { store, storage, clock } = setup();
    for (let index = 0; index < DRAFT_MAX_COUNT + 10; index += 1) {
      clock.time += 1000;
      store.write(HOST, `s${index}`, `text ${index}`);
    }
    store.prune();
    expect(storage.data.size).toBe(DRAFT_MAX_COUNT);
    expect(store.read(HOST, "s0")).toBe("");
    expect(store.read(HOST, "s9")).toBe("");
    expect(store.read(HOST, "s10")).toBe("text 10");
    expect(store.read(HOST, `s${DRAFT_MAX_COUNT + 9}`)).toBe(`text ${DRAFT_MAX_COUNT + 9}`);
  });

  it("drops the oldest until the total fits about a megabyte", () => {
    const { store, clock } = setup();
    const big = "x".repeat(DRAFT_MAX_TEXT - 20_000);
    for (let index = 0; index < 8; index += 1) {
      clock.time += 1000;
      store.write(HOST, `s${index}`, big);
    }
    store.prune();
    // Each entry is 180,000 characters and a key, so five fit in a million.
    expect([0, 1, 2, 3, 4, 5, 6, 7].filter((index) => store.read(HOST, `s${index}`) !== "")).toEqual([3, 4, 5, 6, 7]);
  });

  it("leaves foreign keys alone and removes unreadable draft entries", () => {
    const { store, storage } = setup();
    storage.data.set("waypoint.host", "http://x");
    storage.data.set(draftKey(HOST, "bad"), "{");
    store.prune();
    expect([...storage.data.keys()]).toEqual(["waypoint.host"]);
  });

  it("prunes off the write path, once per interval", () => {
    const { store, idle, clock } = setup();
    store.write(HOST, "s1", "a");
    store.write(HOST, "s1", "ab");
    store.write(HOST, "s1", "abc");
    expect(idle).toHaveLength(1);
    clock.time += 9 * 60 * 1000;
    store.write(HOST, "s1", "abcd");
    expect(idle).toHaveLength(1);
    clock.time += 2 * 60 * 1000;
    store.write(HOST, "s1", "abcde");
    expect(idle).toHaveLength(2);
  });
});
