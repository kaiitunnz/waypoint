import { describe, expect, it } from "vitest";

import {
  attachmentPictures,
  clampZoom,
  dismisses,
  fitPicture,
  isDismissDrag,
  isDoubleTap,
  loadedIndexes,
  maxZoom,
  pictureSize,
  sitsAtBound,
  sizeForFit,
  stepIndex,
  tapZoom,
  tileFit,
  zoomScroll,
} from "./pictures";
import type { AttachmentSpec } from "./types";

const phone = { width: 393, height: 640 };

describe("attachmentPictures", () => {
  const specs: AttachmentSpec[] = [
    { id: "a", filename: "a.png", mime: "image/png", size: 1, kind: "image", width: 20, height: 10 },
    { id: "b", filename: "b.pdf", mime: "application/pdf", size: 1, kind: "file" },
    { id: "c", filename: "c.png", mime: "image/png", size: 1, kind: "image" },
  ];

  it("keeps the pictures, in order, with their sizes and URLs", () => {
    const pictures = attachmentPictures(specs, "http://h", "t k", "s1");
    expect(pictures.map((picture) => picture.key)).toEqual(["a", "c"]);
    expect(pictures[0]).toMatchObject({ name: "a.png", width: 20, height: 10 });
    expect(pictures[0].url).toBe("http://h/api/sessions/s1/attachments/a?token=t%20k");
    expect(pictures[0].thumbnailUrl).toBe("http://h/api/sessions/s1/attachments/a/thumbnail?size=256&token=t%20k");
  });
});

describe("moving", () => {
  it("steps within the list and never wraps", () => {
    expect(stepIndex(0, 3, -1)).toBe(0);
    expect(stepIndex(0, 3, 1)).toBe(1);
    expect(stepIndex(2, 3, 1)).toBe(2);
    expect(stepIndex(1, 3, 10)).toBe(2);
    expect(stepIndex(0, 0, 1)).toBe(0);
  });

  it("loads the shown picture and its neighbours only", () => {
    expect(loadedIndexes(0, 1)).toEqual([0]);
    expect(loadedIndexes(0, 12)).toEqual([0, 1]);
    expect(loadedIndexes(5, 12)).toEqual([5, 6, 4]);
    expect(loadedIndexes(11, 12)).toEqual([11, 10]);
  });
});

describe("fitPicture", () => {
  it("never enlarges past the picture's own pixels", () => {
    expect(fitPicture({ width: 48, height: 48 }, phone)).toEqual({ width: 48, height: 48, tall: false });
  });

  it("contains a picture in the stage", () => {
    expect(fitPicture({ width: 1400, height: 800 }, phone)).toMatchObject({ width: 393, tall: false });
    expect(fitPicture({ width: 780, height: 1688 }, phone).height).toBe(640);
  });

  it("centres a very wide one by containing it", () => {
    const fit = fitPicture({ width: 2400, height: 240 }, phone);
    expect(fit.tall).toBe(false);
    expect(fit.width).toBe(393);
    expect(fit.height).toBeCloseTo(39.3);
  });

  it("gives a very tall one only the width beside its scrollbar", () => {
    expect(fitPicture({ width: 800, height: 4800 }, phone, 382)).toEqual({ width: 382, height: 2292, tall: true });
    expect(fitPicture({ width: 1400, height: 800 }, phone, 382).width).toBe(393);
  });

  it("fills the width with a very tall one, which scrolls", () => {
    const fit = fitPicture({ width: 800, height: 4800 }, phone);
    expect(fit).toEqual({ width: 393, height: 2358, tall: true });
  });

  it("does not fill the width past a tall picture's own width", () => {
    expect(fitPicture({ width: 300, height: 2000 }, { width: 1200, height: 700 })).toMatchObject({ width: 300, tall: true });
  });

  it("leaves a tall picture whole while it fits the height", () => {
    expect(fitPicture({ width: 20, height: 400 }, phone)).toEqual({ width: 20, height: 400, tall: false });
  });
});

describe("sizes to fit from", () => {
  const full = { width: 800, height: 4800 };

  it("takes what the caller knows, then the original", () => {
    expect(sizeForFit({ width: 10, height: 10 }, full, null)).toEqual({ width: 10, height: 10 });
    expect(sizeForFit(null, full, { width: 100, height: 100 })).toEqual(full);
    expect(sizeForFit(null, null, { width: 100, height: 100 })).toEqual({ width: 100, height: 100 });
  });

  it("takes nothing from a preview that may be a cut", () => {
    // A thumbnail cut at 0.42 or 5, with the rounding of its longest side.
    for (const cut of [
      { width: 108, height: 256 },
      { width: 538, height: 1280 },
      { width: 256, height: 51 },
      { width: 256, height: 52 },
    ]) {
      expect(sitsAtBound(cut)).toBe(true);
      expect(sizeForFit(null, null, cut)).toBeNull();
    }
    expect(sitsAtBound({ width: 800, height: 4800 })).toBe(false);
    expect(sitsAtBound({ width: 780, height: 1688 })).toBe(false);
  });

  it("reads a size only when both sides are known", () => {
    expect(pictureSize({ width: 2, height: 3 })).toEqual({ width: 2, height: 3 });
    expect(pictureSize({ width: 2, height: null })).toBeNull();
    expect(pictureSize({ width: 0, height: 3 })).toBeNull();
    expect(pictureSize({})).toBeNull();
  });
});

describe("zoom", () => {
  const natural = { width: 1400, height: 800 };
  const fit = fitPicture(natural, phone);

  it("is bounded by the fitted box below and twice the picture's pixels above", () => {
    expect(maxZoom(natural, fit)).toBeCloseTo((2 * 1400) / 393);
    expect(clampZoom(0.5, maxZoom(natural, fit))).toBe(1);
    expect(clampZoom(100, maxZoom(natural, fit))).toBe(maxZoom(natural, fit));
    expect(maxZoom({ width: 48, height: 48 }, { width: 48, height: 48 })).toBe(4);
  });

  it("taps to the picture's own pixels, at least twice", () => {
    expect(tapZoom(natural, fit)).toBeCloseTo(1400 / 393);
    expect(tapZoom({ width: 48, height: 48 }, { width: 48, height: 48 })).toBe(2);
  });

  it("keeps the point under the finger where it is", () => {
    const focal = { x: 300, y: 320 };
    const scroll = zoomScroll({ fit, stage: phone, from: 1, to: 3, scroll: { x: 0, y: 0 }, focal });
    // The content point under the finger before is under it after.
    const margin = (zoom: number) => Math.max(0, (phone.width - fit.width * zoom) / 2);
    expect((scroll.x + focal.x - margin(3)) / 3).toBeCloseTo((focal.x - margin(1)) / 1);
    // Down the page the fitted box is centred, and the zoomed one is taller than the stage.
    const top = (phone.height - fit.height) / 2;
    expect((scroll.y + focal.y) / 3).toBeCloseTo(focal.y - top);
  });

  it("does not scroll past the picture", () => {
    const scroll = zoomScroll({ fit, stage: phone, from: 3, to: 1, scroll: { x: 500, y: 40 }, focal: { x: 0, y: 0 } });
    expect(scroll).toEqual({ x: 0, y: 0 });
  });
});

describe("tileFit", () => {
  it("cuts a picture that covers the tile from its start", () => {
    expect(tileFit({ width: 800, height: 4800 }, 72)).toEqual({ fit: "cover", position: "left top" });
    expect(tileFit(null, 72)).toEqual({ fit: "cover", position: "left top" });
  });

  it("never enlarges a picture smaller than the tile along an axis", () => {
    expect(tileFit({ width: 48, height: 48 }, 72)).toEqual({ fit: "none", position: "center center" });
    expect(tileFit({ width: 1000, height: 40 }, 72)).toEqual({ fit: "none", position: "left center" });
    expect(tileFit({ width: 40, height: 1000 }, 72)).toEqual({ fit: "none", position: "center top" });
  });
});

describe("gestures", () => {
  it("reads a second tap near the first and soon after as a double tap", () => {
    const first = { x: 10, y: 10, at: 1000 };
    expect(isDoubleTap(null, first)).toBe(false);
    expect(isDoubleTap(first, { x: 20, y: 15, at: 1200 })).toBe(true);
    expect(isDoubleTap(first, { x: 20, y: 15, at: 1500 })).toBe(false);
    expect(isDoubleTap(first, { x: 90, y: 10, at: 1100 })).toBe(false);
  });

  it("takes a downward drag as a swipe to close and leaves others to the browser", () => {
    expect(isDismissDrag(2, 10)).toBe(true);
    expect(isDismissDrag(10, 2)).toBe(false);
    expect(isDismissDrag(0, -10)).toBe(false);
  });

  it("closes past a distance, or on a quick shorter flick", () => {
    expect(dismisses(100, 0)).toBe(true);
    expect(dismisses(50, 1)).toBe(true);
    expect(dismisses(50, 0.1)).toBe(false);
    expect(dismisses(10, 2)).toBe(false);
  });
});
