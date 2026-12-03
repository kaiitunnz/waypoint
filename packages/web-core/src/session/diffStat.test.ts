import { describe, expect, it } from "vitest";

import { diffStatSides, hasDiffStat } from "./diffStat";

const texts = (additions: number, deletions: number) => diffStatSides({ additions, deletions }).map((side) => side.text);

describe("diffStatSides", () => {
  it("shows both sides where both have lines", () => {
    expect(diffStatSides({ additions: 10, deletions: 2 })).toEqual([
      { kind: "add", text: "+10" },
      { kind: "del", text: "−2" },
    ]);
  });

  it("leaves out a side that is zero", () => {
    expect(texts(38, 0)).toEqual(["+38"]);
    expect(texts(0, 1)).toEqual(["−1"]);
  });

  it("shows nothing where no line was counted", () => {
    expect(texts(0, 0)).toEqual([]);
  });
});

describe("hasDiffStat", () => {
  it("is true when either side has lines", () => {
    expect(hasDiffStat({ additions: 1, deletions: 0 })).toBe(true);
    expect(hasDiffStat({ additions: 0, deletions: 4 })).toBe(true);
    expect(hasDiffStat({ additions: 0, deletions: 0 })).toBe(false);
  });
});
