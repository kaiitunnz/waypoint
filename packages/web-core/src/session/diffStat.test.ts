import { describe, expect, it } from "vitest";

import { diffStatSides } from "./diffStat";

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

  it("writes the minus as a minus sign, not a hyphen", () => {
    expect(texts(0, 3)).toEqual(["−3"]);
  });
});
