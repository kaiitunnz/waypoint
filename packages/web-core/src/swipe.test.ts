import { describe, expect, it } from "vitest";

import { SWIPE_EDGE, SWIPE_HOLD_MS, type SwipeStart, isLongPress, mayStartSwipe, swipeAxis, swipeOffset, swipePassed } from "./swipe";

const touch: SwipeStart = { pointerType: "touch", x: 200, width: 393, selecting: false, scrollsSideways: false };

describe("mayStartSwipe", () => {
  it("starts from a finger or pen in the body of the screen", () => {
    expect(mayStartSwipe(touch)).toBe(true);
    expect(mayStartSwipe({ ...touch, pointerType: "pen" })).toBe(true);
    expect(mayStartSwipe({ ...touch, pointerType: "mouse" })).toBe(false);
  });

  it("leaves the edges to the system, selections to text and scrollers to themselves", () => {
    expect(mayStartSwipe({ ...touch, x: SWIPE_EDGE - 1 })).toBe(false);
    expect(mayStartSwipe({ ...touch, x: touch.width - SWIPE_EDGE + 1 })).toBe(false);
    expect(mayStartSwipe({ ...touch, selecting: true })).toBe(false);
    expect(mayStartSwipe({ ...touch, scrollsSideways: true })).toBe(false);
  });
});

describe("swipeAxis", () => {
  it("waits for a drag to leave the tap's slop", () => {
    expect(swipeAxis(-5, 3)).toBeNull();
    expect(swipeAxis(-10, 3)).toBe("swipe");
    expect(swipeAxis(-3, 10)).toBe("scroll");
  });

  it("takes a lean for a drag that must be clearly sideways", () => {
    expect(swipeAxis(-12, 9)).toBe("swipe");
    expect(swipeAxis(-12, 9, 2)).toBe("scroll");
    expect(swipeAxis(-20, 9, 2)).toBe("swipe");
  });
});

describe("a swipe's end", () => {
  it("follows leftward to its limit and acts past its threshold", () => {
    expect(swipeOffset(40, 100)).toBe(0);
    expect(swipeOffset(-40, 100)).toBe(-40);
    expect(swipeOffset(-400, 100)).toBe(-100);
    expect(swipePassed(-63, 64)).toBe(false);
    expect(swipePassed(-64, 64)).toBe(true);
  });
});

describe("isLongPress", () => {
  it("is a press held past the hold before it moved, where a hold is set", () => {
    expect(isLongPress(SWIPE_HOLD_MS, SWIPE_HOLD_MS)).toBe(false);
    expect(isLongPress(SWIPE_HOLD_MS + 1, SWIPE_HOLD_MS)).toBe(true);
    expect(isLongPress(10_000, undefined)).toBe(false);
  });
});
