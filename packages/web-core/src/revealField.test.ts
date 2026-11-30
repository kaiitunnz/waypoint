import { describe, expect, it } from "vitest";

import { scrollDelta } from "./revealField";

describe("scrollDelta", () => {
  const view = { top: 0, bottom: 500 };

  it("is 0 for a field already in view", () => {
    expect(scrollDelta({ top: 100, bottom: 144 }, view)).toBe(0);
  });

  it("scrolls down by what lies below the view, plus a margin", () => {
    expect(scrollDelta({ top: 520, bottom: 564 }, view)).toBe(72);
  });

  it("scrolls up by what lies above the view, plus a margin", () => {
    expect(scrollDelta({ top: -40, bottom: 4 }, view)).toBe(-48);
  });

  it("lines up the top of a field taller than the view", () => {
    expect(scrollDelta({ top: 200, bottom: 900 }, view)).toBe(200);
  });

  describe("with the block that holds the field and its actions", () => {
    const field = { top: 300, bottom: 344 };

    it("scrolls until the whole block is in view when the field already is", () => {
      expect(scrollDelta(field, view, { top: 300, bottom: 420 })).toBe(0);
      expect(scrollDelta(field, view, { top: 300, bottom: 540 })).toBe(48);
    });

    it("keeps the field in view when the block is taller than the view", () => {
      expect(scrollDelta(field, view, { top: 250, bottom: 1200 })).toBe(300);
    });

    it("scrolls up to a field above the view whatever the block", () => {
      expect(scrollDelta({ top: -40, bottom: 4 }, view, { top: -40, bottom: 200 })).toBe(-48);
    });

    it("is the field's own delta when the block is the field", () => {
      expect(scrollDelta(field, view, field)).toBe(scrollDelta(field, view));
    });
  });
});
