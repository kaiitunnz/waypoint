import { describe, expect, it } from "vitest";

import { clampPaneWidth, paneDragDelta, paneKeyDelta, readPaneWidth, renderedPaneWidth, snapPaneWidth, writePaneWidth, type PaneWidthConfig } from "./paneResize";

const config = { storageKey: "k", defaultWidth: 340, min: 260, max: 560, snap: 14 };

describe("clampPaneWidth", () => {
  it("keeps the width in range and within half the window", () => {
    expect(clampPaneWidth(100, config)).toBe(260);
    expect(clampPaneWidth(900, config)).toBe(560);
    expect(clampPaneWidth(500, config, 800)).toBe(400);
    expect(clampPaneWidth(300, config, 300)).toBe(260);
  });
});

describe("snapPaneWidth", () => {
  it("forgets a width near the default", () => {
    expect(snapPaneWidth(354, config)).toBeUndefined();
    expect(snapPaneWidth(326, config)).toBeUndefined();
    expect(snapPaneWidth(355, config)).toBe(355);
    expect(snapPaneWidth(900, config, 1440)).toBe(560);
  });
});

describe("a pane with its seam on the left", () => {
  const left: PaneWidthConfig = { storageKey: "k", defaultWidth: 880, min: 420, max: 1400, snap: 12, edge: "left", viewportShare: 0.7, reserve: 394 };

  it("grows as the pointer moves left and as ArrowLeft is pressed", () => {
    expect(paneDragDelta(left, -50)).toBe(50);
    expect(paneDragDelta(left, 50)).toBe(-50);
    expect(paneKeyDelta(left, "ArrowLeft")).toBe(24);
    expect(paneKeyDelta(left, "ArrowRight")).toBe(-24);
  });

  it("leaves a right seam as it was", () => {
    expect(paneDragDelta(config, 50)).toBe(50);
    expect(paneKeyDelta(config, "ArrowRight")).toBe(24);
    expect(paneKeyDelta(config, "ArrowLeft")).toBe(-24);
    expect(paneKeyDelta(config, "Enter")).toBe(0);
  });

  it("may take its share of the window, but leaves the reserve to the rest", () => {
    expect(clampPaneWidth(1300, left, 1440)).toBe(1008);
    expect(clampPaneWidth(1600, left, 1920)).toBe(1344);
    expect(clampPaneWidth(900, left, 950)).toBe(556);
    expect(clampPaneWidth(100, left, 1440)).toBe(420);
  });
});

describe("a stored width", () => {
  const left: PaneWidthConfig = { storageKey: "k", defaultWidth: 880, min: 420, max: 1400, snap: 12, edge: "left", viewportShare: 0.7, reserve: 394 };
  const storage = (value: string | null) => {
    const store = new Map<string, string>(value === null ? [] : [["k", value]]);
    return {
      store,
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, v: string) => void store.set(key, v),
      removeItem: (key: string) => void store.delete(key),
    };
  };

  it("is read as a positive number, else it is no choice", () => {
    expect(readPaneWidth(storage("1000"), left)).toBe(1000);
    expect(readPaneWidth(storage(null), left)).toBeUndefined();
    expect(readPaneWidth(storage("wide"), left)).toBeUndefined();
    expect(readPaneWidth(storage("-5"), left)).toBeUndefined();
  });

  it("survives a window too narrow for it: the pane draws narrower and the stored width is as it was", () => {
    const area = storage("1000");
    const chosen = readPaneWidth(area, left);
    expect(renderedPaneWidth(chosen, left, 950)).toBe(556);
    expect(renderedPaneWidth(chosen, left, 720)).toBe(420);
    expect(area.store.get("k")).toBe("1000");
    expect(renderedPaneWidth(chosen, left, 1440)).toBe(1000);
  });

  it("draws the default where nothing is chosen, whatever the window", () => {
    expect(renderedPaneWidth(undefined, left, 950)).toBe(880);
    expect(renderedPaneWidth(undefined, left)).toBe(880);
  });

  it("is written when chosen and forgotten when it is the default again", () => {
    const area = storage(null);
    writePaneWidth(area, left, 1000);
    expect(area.store.get("k")).toBe("1000");
    writePaneWidth(area, left, undefined);
    expect(area.store.has("k")).toBe(false);
  });
});
