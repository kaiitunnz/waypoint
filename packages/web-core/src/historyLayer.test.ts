import { describe, expect, it, vi } from "vitest";

import { createHistoryLayer, type HistoryWindow } from "./historyLayer";

// A history of entries whose `back()` lands when told to, as the browser's does.
function fakeWindow(initial: unknown = { route: 1 }) {
  const entries: unknown[] = [initial];
  let at = 0;
  let pending = 0;
  const listeners = new Set<() => void>();
  const win: HistoryWindow = {
    history: {
      get state() {
        return entries[at];
      },
      pushState(data) {
        entries.splice(at + 1, entries.length, data);
        at += 1;
      },
      back() {
        pending += 1;
      },
    },
    addEventListener: (_, listener) => listeners.add(listener),
    removeEventListener: (_, listener) => listeners.delete(listener),
  };
  const pop = () => {
    at = Math.max(0, at - 1);
    for (const listener of [...listeners]) listener();
  };
  return {
    win,
    // The browser's Back button.
    back: pop,
    // Our own `back()` landing.
    settle() {
      while (pending > 0) {
        pending -= 1;
        pop();
      }
    },
    depth: () => at,
    listening: () => listeners.size,
  };
}

describe("createHistoryLayer", () => {
  it("keeps the router's state on the entry it pushes", () => {
    const fake = fakeWindow({ __NA: true });
    createHistoryLayer(fake.win).open(() => {});
    expect(fake.win.history.state).toMatchObject({ __NA: true });
    expect(fake.depth()).toBe(1);
  });

  it("reports Back once and leaves the page under it", () => {
    const fake = fakeWindow();
    const onBack = vi.fn();
    const layer = createHistoryLayer(fake.win);
    layer.open(onBack);
    fake.back();
    expect(onBack).toHaveBeenCalledTimes(1);
    expect(fake.depth()).toBe(0);
    expect(fake.listening()).toBe(0);
  });

  it("pops its entry on close without reporting Back", () => {
    const fake = fakeWindow();
    const onBack = vi.fn();
    const layer = createHistoryLayer(fake.win);
    layer.open(onBack);
    layer.close();
    fake.settle();
    expect(onBack).not.toHaveBeenCalled();
    expect(fake.depth()).toBe(0);
    expect(fake.listening()).toBe(0);
  });

  it("leaves history alone on close once the page has moved on", () => {
    const fake = fakeWindow();
    const layer = createHistoryLayer(fake.win);
    layer.open(() => {});
    fake.win.history.pushState({ route: 2 }, "");
    layer.close();
    fake.settle();
    expect(fake.depth()).toBe(2);
    expect(fake.listening()).toBe(0);
  });

  it("waits for its own Back before opening again", () => {
    const fake = fakeWindow();
    const onBack = vi.fn();
    const layer = createHistoryLayer(fake.win);
    layer.open(() => {});
    layer.close();
    layer.open(onBack);
    fake.settle();
    expect(fake.depth()).toBe(1);
    expect(onBack).not.toHaveBeenCalled();
    fake.back();
    expect(onBack).toHaveBeenCalledTimes(1);
  });

  it("drops an opening that closes again before its own Back lands", () => {
    const fake = fakeWindow();
    const layer = createHistoryLayer(fake.win);
    layer.open(() => {});
    layer.close();
    layer.open(() => {});
    layer.close();
    fake.settle();
    expect(fake.depth()).toBe(0);
    expect(fake.listening()).toBe(0);
    const onBack = vi.fn();
    layer.open(onBack);
    expect(fake.depth()).toBe(1);
    fake.back();
    expect(onBack).toHaveBeenCalledTimes(1);
  });

  it("stays open while Back lands on its own entry", () => {
    const fake = fakeWindow();
    const onBack = vi.fn();
    const layer = createHistoryLayer(fake.win);
    layer.open(onBack);
    fake.win.history.pushState({ route: 2 }, "");
    fake.back();
    expect(onBack).not.toHaveBeenCalled();
    fake.back();
    expect(onBack).toHaveBeenCalledTimes(1);
  });
});

describe("layers over one another", () => {
  it("takes the topmost on Back", () => {
    const fake = fakeWindow();
    const under = vi.fn();
    const over = vi.fn();
    createHistoryLayer(fake.win).open(under);
    createHistoryLayer(fake.win).open(over);
    fake.back();
    expect(over).toHaveBeenCalledTimes(1);
    expect(under).not.toHaveBeenCalled();
    fake.back();
    expect(under).toHaveBeenCalledTimes(1);
    expect(fake.depth()).toBe(0);
    expect(fake.listening()).toBe(0);
  });

  it("pops both when they close together", () => {
    const fake = fakeWindow();
    const under = createHistoryLayer(fake.win);
    const over = createHistoryLayer(fake.win);
    under.open(() => {});
    over.open(() => {});
    over.close();
    under.close();
    fake.settle();
    expect(fake.depth()).toBe(0);
    expect(fake.listening()).toBe(0);
  });

  it("passes over the entry of a layer closed out of turn", () => {
    const fake = fakeWindow();
    const under = createHistoryLayer(fake.win);
    const over = vi.fn();
    under.open(() => {});
    createHistoryLayer(fake.win).open(() => {});
    createHistoryLayer(fake.win).open(over);
    under.close();
    fake.back();
    expect(over).toHaveBeenCalledTimes(1);
    expect(fake.depth()).toBe(2);
  });
});
