import { describe, expect, it } from "vitest";

import { popoverAlign } from "./popoverAlign";

describe("popoverAlign", () => {
  it.each([
    ["an anchor wider than the panel", { left: 100, width: 568 }, 1432, "right"],
    ["an anchor as wide as the panel", { left: 100, width: 480 }, 1432, "right"],
    ["a narrower anchor with room to its right", { left: 325, width: 420 }, 1432, "left"],
    ["a narrower anchor with just the room", { left: 100, width: 420 }, 580, "left"],
    ["a narrower anchor near the window's right edge", { left: 101, width: 420 }, 580, "right"],
  ] as const)("lines up with %s", (_case, anchor, windowRight, align) => {
    expect(popoverAlign(anchor, 480, windowRight)).toBe(align);
  });
});
