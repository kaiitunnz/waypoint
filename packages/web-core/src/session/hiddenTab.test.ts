import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { HIDDEN_LONG_MS, watchHiddenLong } from "./hiddenTab";

function page() {
  const target = new EventTarget() as EventTarget & { visibilityState: DocumentVisibilityState };
  target.visibilityState = "visible";
  const show = (state: DocumentVisibilityState) => {
    target.visibilityState = state;
    target.dispatchEvent(new Event("visibilitychange"));
  };
  return { target, show };
}

describe("watchHiddenLong", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("reports a page hidden for ten minutes, until it is shown", () => {
    const { target, show } = page();
    const report = vi.fn();
    watchHiddenLong(report, target);
    show("hidden");
    expect(HIDDEN_LONG_MS).toBe(600_000);
    vi.advanceTimersByTime(HIDDEN_LONG_MS - 1);
    expect(report).not.toHaveBeenCalledWith(true);
    vi.advanceTimersByTime(1);
    expect(report).toHaveBeenLastCalledWith(true);
    show("visible");
    expect(report).toHaveBeenLastCalledWith(false);
  });

  it("counts from the latest hiding, and never reports a visible page", () => {
    const { target, show } = page();
    const report = vi.fn();
    watchHiddenLong(report, target);
    vi.advanceTimersByTime(HIDDEN_LONG_MS * 2);
    for (let visit = 0; visit < 3; visit += 1) {
      show("hidden");
      vi.advanceTimersByTime(HIDDEN_LONG_MS / 2);
      show("visible");
    }
    expect(report).not.toHaveBeenCalledWith(true);
  });

  it("stops watching, pending report included", () => {
    const { target, show } = page();
    const report = vi.fn();
    const stop = watchHiddenLong(report, target);
    show("hidden");
    stop();
    vi.advanceTimersByTime(HIDDEN_LONG_MS);
    show("hidden");
    vi.advanceTimersByTime(HIDDEN_LONG_MS);
    expect(report).not.toHaveBeenCalledWith(true);
  });
});
