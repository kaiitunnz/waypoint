import { describe, expect, it } from "vitest";

import { findKeyAction, subsequencePositions, subsequenceRuns } from "./find";

describe("findKeyAction", () => {
  it("moves down and up within the results", () => {
    expect(findKeyAction("ArrowDown", 0, 3)).toEqual({ type: "move", index: 1 });
    expect(findKeyAction("ArrowDown", 2, 3)).toEqual({ type: "move", index: 2 });
    expect(findKeyAction("ArrowUp", 2, 3)).toEqual({ type: "move", index: 1 });
    expect(findKeyAction("ArrowUp", 0, 3)).toEqual({ type: "move", index: 0 });
  });

  it("stays on the first row over no results", () => {
    expect(findKeyAction("ArrowDown", 0, 0)).toEqual({ type: "move", index: 0 });
  });

  it("picks the active row on Enter and clears on Escape", () => {
    expect(findKeyAction("Enter", 2, 5)).toEqual({ type: "pick", index: 2 });
    expect(findKeyAction("Escape", 0, 0)).toEqual({ type: "clear" });
  });

  it("leaves every other key alone", () => {
    expect(findKeyAction("a", 0, 3)).toBeNull();
    expect(findKeyAction("Tab", 0, 3)).toBeNull();
  });
});

describe("subsequenceRuns", () => {
  it("marks the greedy subsequence, case-insensitively", () => {
    expect(subsequenceRuns("runtime.py", "rtp")).toEqual([
      { text: "r", hit: true },
      { text: "un", hit: false },
      { text: "t", hit: true },
      { text: "ime.", hit: false },
      { text: "p", hit: true },
      { text: "y", hit: false },
    ]);
    expect(subsequenceRuns("Runtime", "RT")).toEqual([
      { text: "R", hit: true },
      { text: "un", hit: false },
      { text: "t", hit: true },
      { text: "ime", hit: false },
    ]);
  });

  it("joins neighbouring hits into one run", () => {
    expect(subsequenceRuns("runtime", "run")).toEqual([
      { text: "run", hit: true },
      { text: "time", hit: false },
    ]);
  });

  it("is plain text for an empty query or one that does not match through", () => {
    expect(subsequenceRuns("runtime", "")).toEqual([{ text: "runtime", hit: false }]);
    expect(subsequenceRuns("abc", "xyz")).toEqual([{ text: "abc", hit: false }]);
  });

  it("marks only the part of a query that matched in order", () => {
    expect(subsequenceRuns("abc", "azc")).toEqual([
      { text: "a", hit: true },
      { text: "bc", hit: false },
    ]);
  });
});

describe("subsequencePositions", () => {
  it("lists where the greedy subsequence matched", () => {
    expect(subsequencePositions("runtime.py", "rtp")).toEqual([0, 3, 8]);
    expect(subsequencePositions("Runtime", "RT")).toEqual([0, 3]);
    expect(subsequencePositions("abc", "azc")).toEqual([0]);
    expect(subsequencePositions("abc", "")).toEqual([]);
  });
});
