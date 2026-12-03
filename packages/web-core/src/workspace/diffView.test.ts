import { describe, expect, it } from "vitest";

import type { EventDiffPreviewFile } from "../events";
import type { DiffLine, DiffLineKind } from "../highlight";
import {
  EXPAND_STEP,
  buildDisplay,
  buildSplitDisplay,
  buildSplitPairs,
  chooseLayout,
  computeSegments,
  diffEmptyReason,
  diffRows,
  expandEveryFold,
  expandFold,
  foldSegments,
  gutterWidth,
  hiddenLines,
} from "./diffView";

let counter = 0;
const line = (kind: DiffLineKind, oldNo: number | null = null, newNo: number | null = null): DiffLine => ({
  kind,
  oldNo,
  newNo,
  tokens: [{ text: `${kind}${counter++}`, className: "" }],
});
const context = (n: number) => line("context", n, n);
const contexts = (from: number, count: number) => Array.from({ length: count }, (_, i) => context(from + i));

describe("diffRows and gutterWidth", () => {
  it("drops the file and hunk headers", () => {
    const rows = diffRows([line("meta"), line("hunk"), context(1), line("add", null, 2)]);
    expect(rows.map((r) => r.kind)).toEqual(["context", "add"]);
  });

  it("sizes a gutter to the largest line number", () => {
    expect(gutterWidth([])).toBe("1ch");
    expect(gutterWidth([context(9), line("add", null, 120)])).toBe("3ch");
  });
});

describe("computeSegments", () => {
  it("folds the unchanged runs between changes and keeps three lines around each", () => {
    const rows = [...contexts(1, 10), line("add", null, 11), ...contexts(11, 10)];
    const segments = computeSegments(rows);
    expect(segments.filter((s) => s.type === "fold")).toEqual([
      { type: "fold", key: "fold-0", start: 0, end: 7 },
      { type: "fold", key: "fold-14", start: 14, end: 21 },
    ]);
  });

  it("folds a run from the minimum number of hidden lines, not before", () => {
    // Three lines of context stay on each side of a change, so a run of n lines hides n - 6.
    const run = (n: number) => computeSegments([line("add", null, 1), ...contexts(1, n), line("del", 2, null)]);
    expect(run(9).some((s) => s.type === "fold")).toBe(false);
    expect(run(10).some((s) => s.type === "fold")).toBe(true);
  });

  it("has no folds in a diff that is all changes", () => {
    expect(computeSegments([line("add", null, 1), line("add", null, 2)]).every((s) => s.type === "row")).toBe(true);
  });
});

describe("fold position", () => {
  const folds = (rows: ReturnType<typeof contexts>) => {
    const segments = computeSegments(rows);
    return buildDisplay(segments, rows, {}).filter((d) => d.type === "fold");
  };

  it("marks the run before the first change as the top and the run after the last as the bottom", () => {
    expect(folds([...contexts(1, 20), line("add", null, 21)])).toMatchObject([{ isTop: true, isBottom: false }]);
    expect(folds([line("add", null, 1), ...contexts(1, 20)])).toMatchObject([{ isTop: false, isBottom: true }]);
  });

  it("marks a run between two changes as neither", () => {
    expect(folds([line("add", null, 1), ...contexts(1, 20), line("del", 21, null)])).toMatchObject([{ isTop: false, isBottom: false }]);
  });
});

describe("folds", () => {
  const rows = [...contexts(1, 60), line("add", null, 61), ...contexts(61, 3)];
  const segments = computeSegments(rows);
  const spans = foldSegments(segments);
  const key = [...spans.keys()][0];

  it("shows a fold's whole run as one row with its count", () => {
    const display = buildDisplay(segments, rows, {});
    const fold = display.find((d) => d.type === "fold");
    expect(fold).toMatchObject({ type: "fold", key, count: 57, isTop: true, isBottom: false });
    expect(hiddenLines(display)).toBe(57);
  });

  it("reveals the lines below the content above with a down step", () => {
    const folds = expandFold(spans, {}, key, "down");
    const display = buildDisplay(segments, rows, folds);
    expect(display.find((d) => d.type === "fold")).toMatchObject({ count: 57 - EXPAND_STEP });
    expect(display.slice(0, EXPAND_STEP).every((d) => d.type === "line")).toBe(true);
  });

  it("reveals the whole run with an all step", () => {
    const display = buildDisplay(segments, rows, expandFold(spans, {}, key, "all"));
    expect(display.some((d) => d.type === "fold")).toBe(false);
    expect(display).toHaveLength(rows.length);
  });

  it("reveals the lines above the content below with an up step", () => {
    const folds = expandFold(spans, {}, key, "up");
    const display = buildDisplay(segments, rows, folds);
    const at = display.findIndex((d) => d.type === "fold");
    expect(at).toBe(0);
    expect(display[1]).toMatchObject({ type: "line" });
    expect(display.filter((d) => d.type === "line")).toHaveLength(rows.length - (57 - EXPAND_STEP));
  });

  it("never reveals more than a fold holds", () => {
    let folds = {};
    for (let i = 0; i < 5; i += 1) folds = expandFold(spans, folds, key, "down");
    const display = buildDisplay(segments, rows, folds);
    expect(display.some((d) => d.type === "fold")).toBe(false);
    expect(display).toHaveLength(rows.length);
  });

  it("opens every fold at once", () => {
    const display = buildDisplay(segments, rows, expandEveryFold(spans));
    expect(hiddenLines(display)).toBe(0);
    expect(display).toHaveLength(rows.length);
  });
});

describe("buildSplitPairs", () => {
  it("mirrors context and pairs deletions with the additions that replace them", () => {
    const d1 = line("del", 5, null);
    const d2 = line("del", 6, null);
    const a1 = line("add", null, 5);
    const c = context(7);
    const pairs = buildSplitPairs([d1, d2, a1, c]);
    expect(pairs).toEqual([
      { left: d1, right: a1 },
      { left: d2, right: null },
      { left: c, right: c },
    ]);
  });

  it("leaves the left blank for a pure addition", () => {
    const a = line("add", null, 1);
    expect(buildSplitPairs([a])).toEqual([{ left: null, right: a }]);
  });
});

describe("buildSplitDisplay", () => {
  it("pairs the lines of each run on its own, folds standing between", () => {
    const rows = [...contexts(1, 20), line("del", 21, null), line("add", null, 21), ...contexts(22, 20)];
    const display = buildDisplay(computeSegments(rows), rows, {});
    const split = buildSplitDisplay(display);
    expect(split.map((s) => s.type)).toEqual([
      "fold",
      ...Array.from({ length: 3 + 1 + 3 }, () => "pair"),
      "fold",
    ]);
  });
});

describe("diffEmptyReason", () => {
  const file = (patch: Partial<EventDiffPreviewFile>): EventDiffPreviewFile => ({
    path: "a",
    changeType: "update",
    diff: "x",
    additions: 0,
    deletions: 0,
    truncated: false,
    binary: false,
    ...patch,
  });

  it("explains each way a diff can be empty", () => {
    expect(diffEmptyReason(undefined, [])).toBe("No changes against HEAD");
    expect(diffEmptyReason(file({ binary: true, diff: "" }), [])).toBe("Binary file — open the Content tab.");
    expect(diffEmptyReason(file({ binary: true, diff: "" }), [], "Binary file")).toBe("Binary file");
    expect(diffEmptyReason(file({ unavailableReason: "Too big" }), [context(1)])).toBe("Too big");
    expect(diffEmptyReason(file({ diff: "" }), [])).toBe("No diff content available.");
    expect(diffEmptyReason(file({}), [context(1)])).toBeNull();
  });
});

describe("chooseLayout", () => {
  it("takes the reader's choice, else Split where there is room", () => {
    expect(chooseLayout(null, true)).toBe("split");
    expect(chooseLayout(null, false)).toBe("inline");
    expect(chooseLayout("inline", true)).toBe("inline");
    expect(chooseLayout("split", false)).toBe("split");
    expect(chooseLayout("split", true, false)).toBe("inline");
    expect(chooseLayout(null, true, false)).toBe("inline");
  });
});
