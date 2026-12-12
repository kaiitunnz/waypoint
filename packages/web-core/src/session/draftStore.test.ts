import { describe, expect, it } from "vitest";

import {
  createDraftStore,
  DRAFT_MAX_AGE_MS,
  DRAFT_MAX_COUNT,
  DRAFT_MAX_TEXT,
  DraftWriter,
  draftKey,
  type DraftStoreOptions,
  type DraftTimers,
} from "./draftStore";

class MemoryStorage {
  readonly data = new Map<string, string>();
  reads = 0;
  writes = 0;
  failing = false;
  get length() {
    return this.data.size;
  }
  key(index: number) {
    return [...this.data.keys()][index] ?? null;
  }
  getItem(key: string) {
    if (this.failing) throw new Error("blocked");
    this.reads += 1;
    return this.data.get(key) ?? null;
  }
  setItem(key: string, value: string) {
    if (this.failing) throw new Error("full");
    this.writes += 1;
    this.data.set(key, value);
  }
  removeItem(key: string) {
    if (this.failing) throw new Error("blocked");
    this.data.delete(key);
  }
}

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

class FakeTimers implements DraftTimers {
  private next = 1;
  readonly pending = new Map<number, { run: () => void; at: number }>();
  now = 0;
  set(run: () => void, ms: number) {
    const handle = this.next++;
    this.pending.set(handle, { run, at: this.now + ms });
    return handle;
  }
  clear(handle: unknown) {
    this.pending.delete(handle as number);
  }
  advance(ms: number) {
    this.now += ms;
    for (const [handle, timer] of [...this.pending]) {
      if (timer.at <= this.now) {
        this.pending.delete(handle);
        timer.run();
      }
    }
  }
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

  it("does not let an open field write back the text of a session forgotten under it", () => {
    const { store } = setup();
    const timers = new FakeTimers();
    store.write(HOST, "s1", "hello");
    const draft = new DraftWriter(store, HOST, "s1", "hello", 500, timers);
    draft.set("hello and more");
    store.forget(HOST, "s1");
    draft.dispose();
    timers.advance(1000);
    expect(store.read(HOST, "s1")).toBe("");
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

describe("draft writer", () => {
  function writer(initial = "") {
    const parts = setup();
    const timers = new FakeTimers();
    parts.store.write(HOST, "s1", initial);
    parts.storage.writes = 0;
    return { ...parts, timers, draft: new DraftWriter(parts.store, HOST, "s1", initial, 500, timers) };
  }

  it("writes nothing per keystroke and once after the pause", () => {
    const { draft, timers, storage, store } = writer();
    for (const text of ["t", "ty", "typ", "typi", "typing"]) {
      timers.advance(100);
      draft.set(text);
    }
    expect(storage.writes).toBe(0);
    expect(timers.pending.size).toBe(1);
    timers.advance(499);
    expect(storage.writes).toBe(0);
    timers.advance(1);
    expect(storage.writes).toBe(1);
    expect(store.read(HOST, "s1")).toBe("typing");
  });

  it("writes the latest text, not the one that armed the timer", () => {
    const { draft, timers, store } = writer();
    draft.set("first");
    timers.advance(300);
    draft.set("second");
    timers.advance(500);
    expect(store.read(HOST, "s1")).toBe("second");
  });

  it("does not write a text the store already holds", () => {
    const { draft, timers, storage } = writer("same");
    draft.set("same");
    expect(timers.pending.size).toBe(0);
    draft.set("different");
    draft.set("same");
    expect(timers.pending.size).toBe(0);
    expect(storage.writes).toBe(0);
  });

  it("clears at once when the field is emptied, with no timer left", () => {
    const { draft, timers, storage, store } = writer("kept");
    draft.set("kept more");
    draft.set("");
    expect(storage.data.size).toBe(0);
    expect(timers.pending.size).toBe(0);
    timers.advance(1000);
    expect(store.read(HOST, "s1")).toBe("");
  });

  it("flushes the latest text at once, and only once", () => {
    const { draft, timers, storage, store } = writer();
    draft.set("typing");
    draft.flush();
    expect(store.read(HOST, "s1")).toBe("typing");
    expect(storage.writes).toBe(1);
    timers.advance(1000);
    draft.flush();
    expect(storage.writes).toBe(1);
  });

  it("flushes on dispose and then ignores late calls and timers", () => {
    const { draft, timers, store } = writer();
    draft.set("leaving");
    draft.dispose();
    expect(store.read(HOST, "s1")).toBe("leaving");
    draft.set("late");
    timers.advance(1000);
    draft.flush();
    expect(store.read(HOST, "s1")).toBe("leaving");
  });

  it("holds a send: clears the stored text, and no timer or flush brings that text back", () => {
    const { draft, timers, store } = writer("draft");
    draft.set("draft plus");
    timers.advance(500);
    expect(store.read(HOST, "s1")).toBe("draft plus");
    draft.hold();
    expect(store.read(HOST, "s1")).toBe("");
    draft.set("draft plus");
    timers.advance(2000);
    draft.flush();
    draft.dispose();
    expect(store.read(HOST, "s1")).toBe("");
  });

  it("stores text typed while a send is out, even when the person leaves before it ends", () => {
    const { draft, timers, store } = writer();
    draft.set("sent");
    timers.advance(500);
    draft.hold();
    draft.set("");
    draft.set("next");
    timers.advance(500);
    expect(store.read(HOST, "s1")).toBe("next");
    draft.set("next more");
    draft.dispose();
    expect(store.read(HOST, "s1")).toBe("next more");
  });

  it("stores what the field kept of a send that went after the person left", () => {
    const { draft, timers, store } = writer();
    draft.set("edited");
    timers.advance(500);
    draft.hold();
    draft.dispose();
    draft.release(true, "edited");
    expect(store.read(HOST, "s1")).toBe("edited");
  });

  it("stores nothing for a send that went and ends after the person left", () => {
    const { draft, timers, store } = writer();
    draft.set("queued");
    timers.advance(500);
    draft.hold();
    draft.dispose();
    draft.release(true);
    draft.set("queued");
    draft.flush();
    timers.advance(2000);
    expect(store.read(HOST, "s1")).toBe("");
    expect(timers.pending.size).toBe(0);
  });

  it("stores the text of a send that failed after the person left, unless newer text is stored", () => {
    const { draft, timers, store } = writer();
    draft.set("will fail");
    timers.advance(500);
    draft.hold();
    draft.dispose();
    draft.release(false);
    expect(store.read(HOST, "s1")).toBe("will fail");
    expect(timers.pending.size).toBe(0);

    const other = writer();
    other.draft.set("old");
    other.timers.advance(500);
    other.draft.hold();
    other.draft.dispose();
    other.store.write(HOST, "s1", "typed since, in another field");
    other.draft.release(false);
    expect(other.store.read(HOST, "s1")).toBe("typed since, in another field");
  });

  it("never rewrites the text it opened with, so another tab's clear is not undone", () => {
    const { draft, timers, storage, store } = writer("stale");
    draft.set("stale");
    draft.flush();
    store.clear(HOST, "s1");
    draft.flush();
    draft.dispose();
    timers.advance(2000);
    expect(storage.writes).toBe(0);
    expect(store.read(HOST, "s1")).toBe("");
  });

  it("stores at once the text a send that did not go left in the field", () => {
    const { draft, timers, store } = writer();
    draft.set("queued");
    timers.advance(500);
    draft.hold();
    expect(store.read(HOST, "s1")).toBe("");
    draft.release(false);
    expect(store.read(HOST, "s1")).toBe("queued");
    expect(timers.pending.size).toBe(0);
  });

  it("keeps the text of a send that failed when the person leaves before the pause is over", () => {
    const { draft, timers, store } = writer();
    draft.set("queued");
    timers.advance(500);
    draft.hold();
    draft.release(false);
    expect(store.read(HOST, "s1")).toBe("queued");
    draft.dispose();
    timers.advance(2000);
    expect(store.read(HOST, "s1")).toBe("queued");
  });

  it("keeps the text of a send that failed even when the page is hidden at once", () => {
    const { draft, timers, store } = writer();
    draft.set("terminal text");
    timers.advance(500);
    draft.hold();
    draft.release(false);
    expect(store.read(HOST, "s1")).toBe("terminal text");
    draft.flush();
    expect(store.read(HOST, "s1")).toBe("terminal text");
  });

  it("does not store the sent text on a flush before the field reports its emptied text", () => {
    const { draft, timers, store } = writer();
    draft.set("sent");
    timers.advance(500);
    draft.hold();
    draft.release(true);
    draft.flush();
    draft.dispose();
    expect(store.read(HOST, "s1")).toBe("");
    timers.advance(2000);
    expect(store.read(HOST, "s1")).toBe("");
    expect(timers.pending.size).toBe(0);
  });

  it("stores the text typed while a send was out, once the send went", () => {
    const { draft, timers, store } = writer();
    draft.set("sent");
    timers.advance(500);
    draft.hold();
    draft.set("");
    draft.set("next");
    draft.release(true);
    draft.dispose();
    timers.advance(2000);
    expect(store.read(HOST, "s1")).toBe("next");
  });

  it("stays clear after a held send that emptied the field", () => {
    const { draft, timers, store } = writer();
    draft.set("sent");
    timers.advance(500);
    draft.hold();
    draft.set("");
    draft.release(true);
    timers.advance(2000);
    expect(store.read(HOST, "s1")).toBe("");
    expect(timers.pending.size).toBe(0);
  });

  it("stores a text that returned after a failed send", () => {
    const { draft, timers, store } = writer();
    draft.set("will fail");
    timers.advance(500);
    draft.hold();
    draft.set("");
    draft.set("will fail");
    draft.release(false);
    expect(store.read(HOST, "s1")).toBe("will fail");
    timers.advance(500);
    expect(store.read(HOST, "s1")).toBe("will fail");
  });

  it("stores at once the text of an immediate send that failed, though the field was emptied for it", () => {
    const { draft, timers, store } = writer();
    draft.set("will fail");
    timers.advance(500);
    draft.hold();
    draft.set("");
    draft.release(false);
    expect(store.read(HOST, "s1")).toBe("will fail");
    draft.set("will fail");
    timers.advance(500);
    expect(store.read(HOST, "s1")).toBe("will fail");
  });

  it("keeps the text of a failed immediate send when the field never gets it back, as after an expired login", () => {
    const { draft, timers, store } = writer();
    draft.set("will fail");
    timers.advance(500);
    draft.hold();
    draft.set("");
    draft.release(false);
    draft.dispose();
    timers.advance(2000);
    expect(store.read(HOST, "s1")).toBe("will fail");
  });

  it("does not bring a failed text back once the person empties the field that got it again", () => {
    const { draft, timers, store } = writer();
    draft.set("will fail");
    timers.advance(500);
    draft.hold();
    draft.set("");
    draft.release(false);
    draft.set("will fail");
    draft.set("");
    timers.advance(2000);
    expect(store.read(HOST, "s1")).toBe("");
  });

  it("stores the text a sent send left in the field", () => {
    const { draft, timers, store } = writer();
    draft.set("edited while it went");
    timers.advance(500);
    draft.hold();
    draft.release(true, "edited while it went");
    expect(store.read(HOST, "s1")).toBe("");
    timers.advance(500);
    expect(store.read(HOST, "s1")).toBe("edited while it went");
  });

  it("survives a blocked store while typing, and stores the next text once it recovers", () => {
    const { draft, timers, storage, store } = writer();
    storage.failing = true;
    expect(() => {
      draft.set("typing");
      timers.advance(500);
      draft.flush();
      draft.hold();
      draft.release(false);
    }).not.toThrow();
    storage.failing = false;
    draft.set("typing on");
    timers.advance(500);
    expect(store.read(HOST, "s1")).toBe("typing on");
  });
});
