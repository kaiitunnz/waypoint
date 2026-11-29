import { describe, expect, it } from "vitest";

import { placeTooltip, type Box } from "./tooltipPlacement";

const region: Box = { left: 0, top: 0, right: 1000, bottom: 800 };
const box = (left: number, top: number, width: number, height = 20): Box => ({ left, top, right: left + width, bottom: top + height });

describe("placeTooltip", () => {
  it("drops below an anchor in the left half, starting at its left edge", () => {
    const placed = placeTooltip(box(100, 100, 120), { width: 200, height: 40 }, region);
    expect(placed).toMatchObject({ left: 100, top: 126, width: 200 });
  });

  it("grows left from an anchor in the right half, ending at its right edge", () => {
    const placed = placeTooltip(box(800, 100, 150), { width: 300, height: 40 }, region);
    expect(placed.left).toBe(650);
    expect(placed.left + placed.width).toBe(950);
  });

  it("shifts back inside the region where the anchor's side would run past an edge", () => {
    const right = placeTooltip(box(900, 100, 90), { width: 300, height: 40 }, region);
    expect(right.left + right.width).toBeLessThanOrEqual(1000 - 8);
    const left = placeTooltip(box(20, 100, 60), { width: 300, height: 40 }, region, { margin: 8 });
    expect(left.left).toBeGreaterThanOrEqual(8);
    // An anchor in the right half whose right edge is near the left edge of a narrow region.
    const narrow = placeTooltip(box(160, 100, 100), { width: 300, height: 40 }, { left: 0, top: 0, right: 300, bottom: 800 });
    expect(narrow.left).toBeGreaterThanOrEqual(8);
    expect(narrow.left + narrow.width).toBeLessThanOrEqual(292);
  });

  it("narrows to the region when the tooltip is wider than it", () => {
    const placed = placeTooltip(box(10, 100, 50), { width: 600, height: 40 }, { left: 0, top: 0, right: 320, bottom: 800 });
    expect(placed.width).toBe(304);
    expect(placed.left).toBe(8);
  });

  it("rises above an anchor near the bottom when that is where it fits", () => {
    const placed = placeTooltip(box(100, 770, 120), { width: 200, height: 60 }, region);
    expect(placed.top).toBe(770 - 6 - 60);
    expect(placed.maxHeight).toBeGreaterThanOrEqual(60);
  });

  it("takes the side with more room, and bounds its height to it, when neither fits", () => {
    const placed = placeTooltip(box(100, 300, 120), { width: 200, height: 900 }, region);
    // Above has 300 - 6 - 8 = 286; below has 800 - 8 - 326 = 466.
    expect(placed.top).toBe(326);
    expect(placed.maxHeight).toBe(466);
  });

  it("prefers above when asked and it fits, below otherwise", () => {
    expect(placeTooltip(box(100, 300, 120), { width: 200, height: 40 }, region, { prefer: "above" }).top).toBe(300 - 6 - 40);
    expect(placeTooltip(box(100, 20, 120), { width: 200, height: 40 }, region, { prefer: "above" }).top).toBe(46);
  });

  it("measures the region from its own corner, as the visual viewport sits within the layout one", () => {
    const shifted: Box = { left: 200, top: 100, right: 500, bottom: 400 };
    const placed = placeTooltip(box(210, 120, 60), { width: 400, height: 40 }, shifted);
    expect(placed.left).toBe(208);
    expect(placed.width).toBe(284);
  });
});
