import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { MemoryStorage } from "../test-helpers";
import { createDraftStore } from "./draftStore";
import { DraftWriter } from "./draftWriter";

const HOST = "http://127.0.0.1:8797";

function writer(initial = "") {
  const storage = new MemoryStorage();
  const store = createDraftStore({ storage: () => storage, now: () => Date.now(), idle: () => {} });
  store.write(HOST, "s1", initial);
  storage.writes = 0;
  return { storage, store, draft: new DraftWriter(store, HOST, "s1", initial) };
}

const advance = (ms: number) => vi.advanceTimersByTime(ms);

describe("draft writer", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("writes nothing per keystroke and once after the pause, the latest text", () => {
    const { draft, storage, store } = writer();
    for (const text of ["t", "ty", "typ", "typi", "typing"]) {
      advance(100);
      draft.set(text);
    }
    expect(storage.writes).toBe(0);
    expect(vi.getTimerCount()).toBe(1);
    advance(499);
    expect(storage.writes).toBe(0);
    advance(1);
    expect(storage.writes).toBe(1);
    expect(store.read(HOST, "s1")).toBe("typing");
  });

  it("does not write a text the store already holds", () => {
    const { draft, storage } = writer("same");
    draft.set("same");
    expect(vi.getTimerCount()).toBe(0);
    draft.set("different");
    draft.set("same");
    expect(vi.getTimerCount()).toBe(0);
    expect(storage.writes).toBe(0);
  });

  it("never rewrites the text it opened with, so another tab's clear is not undone", () => {
    const { draft, storage, store } = writer("stale");
    draft.flush();
    store.clear(HOST, "s1");
    draft.flush();
    draft.dispose();
    advance(2000);
    expect(storage.writes).toBe(0);
    expect(store.read(HOST, "s1")).toBe("");
  });

  it("clears at once when the field is emptied, with no timer left", () => {
    const { draft, storage, store } = writer("kept");
    draft.set("kept more");
    draft.set("");
    expect(storage.data.size).toBe(0);
    expect(vi.getTimerCount()).toBe(0);
    advance(1000);
    expect(store.read(HOST, "s1")).toBe("");
  });

  it("flushes the latest text at once, and only once", () => {
    const { draft, storage, store } = writer();
    draft.set("typing");
    draft.flush();
    expect(store.read(HOST, "s1")).toBe("typing");
    expect(storage.writes).toBe(1);
    advance(1000);
    draft.flush();
    expect(storage.writes).toBe(1);
  });

  it("flushes on dispose and then ignores late calls and timers", () => {
    const { draft, store } = writer();
    draft.set("leaving");
    draft.dispose();
    expect(store.read(HOST, "s1")).toBe("leaving");
    draft.set("late");
    advance(1000);
    draft.flush();
    expect(store.read(HOST, "s1")).toBe("leaving");
  });

  it("does not write back the text of a session forgotten under it", () => {
    const { draft, store } = writer("hello");
    draft.set("hello and more");
    store.forget(HOST, "s1");
    draft.dispose();
    advance(1000);
    expect(store.read(HOST, "s1")).toBe("");
  });

  it("survives a blocked store while typing, and stores the next text once it recovers", () => {
    const { draft, storage, store } = writer();
    storage.failing = true;
    expect(() => {
      draft.set("typing");
      advance(500);
      draft.flush();
      draft.hold();
      draft.release(false);
    }).not.toThrow();
    storage.failing = false;
    draft.set("typing on");
    advance(500);
    expect(store.read(HOST, "s1")).toBe("typing on");
  });

  describe("a send in flight", () => {
    it("clears the stored text, and no timer or flush brings that text back", () => {
      const { draft, store } = writer("draft");
      draft.set("draft plus");
      advance(500);
      expect(store.read(HOST, "s1")).toBe("draft plus");
      draft.hold();
      expect(store.read(HOST, "s1")).toBe("");
      draft.set("draft plus");
      advance(2000);
      draft.flush();
      draft.dispose();
      expect(store.read(HOST, "s1")).toBe("");
    });

    it("stores the text typed meanwhile, before the send ends and after it went", () => {
      const { draft, store } = writer();
      draft.set("sent");
      advance(500);
      draft.hold();
      draft.set("");
      draft.set("next");
      advance(500);
      expect(store.read(HOST, "s1")).toBe("next");
      draft.set("next more");
      draft.release(true);
      draft.dispose();
      expect(store.read(HOST, "s1")).toBe("next more");
    });

    it("stores the sent text typed again, while the send is out and when it ends", () => {
      const { draft, store } = writer();
      draft.set("continue");
      advance(500);
      draft.hold();
      draft.set("");
      draft.set("continue");
      advance(500);
      expect(store.read(HOST, "s1")).toBe("continue");

      draft.set("");
      draft.set("continue");
      draft.release(true);
      advance(500);
      expect(store.read(HOST, "s1")).toBe("continue");
    });
  });

  describe("a send that went", () => {
    it("does not store the sent text before the field reports its emptied text", () => {
      const { draft, store } = writer();
      draft.set("sent");
      advance(500);
      draft.hold();
      draft.release(true);
      draft.flush();
      draft.dispose();
      advance(2000);
      expect(store.read(HOST, "s1")).toBe("");
      expect(vi.getTimerCount()).toBe(0);
    });

    it("stays clear when the field was emptied for it", () => {
      const { draft, store } = writer();
      draft.set("sent");
      advance(500);
      draft.hold();
      draft.set("");
      draft.release(true);
      advance(2000);
      expect(store.read(HOST, "s1")).toBe("");
      expect(vi.getTimerCount()).toBe(0);
    });

    it("stores the text the field keeps, after the pause", () => {
      const { draft, store } = writer();
      draft.set("edited while it went");
      advance(500);
      draft.hold();
      draft.release(true, "edited while it went");
      expect(store.read(HOST, "s1")).toBe("");
      advance(500);
      expect(store.read(HOST, "s1")).toBe("edited while it went");
    });

    it("stores nothing when it ends after the person left, and the field's kept text when it has one", () => {
      const { draft, store } = writer();
      draft.set("queued");
      advance(500);
      draft.hold();
      draft.dispose();
      draft.release(true);
      draft.set("queued");
      draft.flush();
      advance(2000);
      expect(store.read(HOST, "s1")).toBe("");
      expect(vi.getTimerCount()).toBe(0);

      const kept = writer();
      kept.draft.set("edited");
      advance(500);
      kept.draft.hold();
      kept.draft.dispose();
      kept.draft.release(true, "edited");
      expect(kept.store.read(HOST, "s1")).toBe("edited");
    });
  });

  describe("a send that did not go", () => {
    it("stores the text the field kept at once, and nothing later undoes it", () => {
      const { draft, store } = writer();
      draft.set("queued");
      advance(500);
      draft.hold();
      expect(store.read(HOST, "s1")).toBe("");
      draft.release(false);
      expect(store.read(HOST, "s1")).toBe("queued");
      expect(vi.getTimerCount()).toBe(0);
      draft.flush();
      draft.dispose();
      advance(2000);
      expect(store.read(HOST, "s1")).toBe("queued");
    });

    it("stores at once the text of an immediate send, though the field was emptied for it", () => {
      const { draft, store } = writer();
      draft.set("will fail");
      advance(500);
      draft.hold();
      draft.set("");
      draft.release(false);
      expect(store.read(HOST, "s1")).toBe("will fail");
      draft.set("will fail");
      advance(500);
      expect(store.read(HOST, "s1")).toBe("will fail");
      draft.dispose();
      advance(2000);
      expect(store.read(HOST, "s1")).toBe("will fail");
    });

    it("keeps the text when the field never gets it back, as after an expired login", () => {
      const { draft, store } = writer();
      draft.set("will fail");
      advance(500);
      draft.hold();
      draft.set("");
      draft.release(false);
      draft.dispose();
      advance(2000);
      expect(store.read(HOST, "s1")).toBe("will fail");
    });

    it("stores a text that came back to the field before the send ended", () => {
      const { draft, store } = writer();
      draft.set("will fail");
      advance(500);
      draft.hold();
      draft.set("");
      draft.set("will fail");
      draft.release(false);
      expect(store.read(HOST, "s1")).toBe("will fail");
    });

    it("does not bring the text back once the person empties the field that got it again", () => {
      const { draft, store } = writer();
      draft.set("will fail");
      advance(500);
      draft.hold();
      draft.set("");
      draft.release(false);
      draft.set("will fail");
      draft.set("");
      advance(2000);
      expect(store.read(HOST, "s1")).toBe("");
    });

    it("stores the text after the person left, unless newer text is stored", () => {
      const { draft, store } = writer();
      draft.set("will fail");
      advance(500);
      draft.hold();
      draft.dispose();
      draft.release(false);
      expect(store.read(HOST, "s1")).toBe("will fail");
      expect(vi.getTimerCount()).toBe(0);

      const other = writer();
      other.draft.set("old");
      advance(500);
      other.draft.hold();
      other.draft.dispose();
      other.store.write(HOST, "s1", "typed since, in another field");
      other.draft.release(false);
      expect(other.store.read(HOST, "s1")).toBe("typed since, in another field");
    });
  });
});
