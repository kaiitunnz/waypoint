import { describe, expect, it } from "vitest";

import {
  attachmentPictures,
  clampIndex,
  clampZoom,
  dismisses,
  fitPicture,
  inboxPictures,
  markdownPictureName,
  isDismissDrag,
  isDoubleTap,
  loadedIndexes,
  pendingPictures,
  pictureSize,
  sitsAtBound,
  sizeForFit,
  stepZoom,
  tapZoom,
  tileFit,
  zoomScroll,
  hasWandered,
  pressCloses,
} from "./pictures";
import type { PendingAttachment } from "./hooks/useAttachments";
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

  it("asks a larger thumbnail of a picture that is wide or may be, for the strip's square", () => {
    const sized = (width: number | null, height: number | null) =>
      attachmentPictures([{ ...specs[0], width, height }], "http://h", "t", "s1")[0].thumbnailUrl;
    expect(sized(2400, 240)).toContain("size=640&");
    expect(sized(null, null)).toContain("size=640&");
    expect(sized(1400, 800)).toContain("size=256&");
    expect(sized(800, 4800)).toContain("size=256&");
  });
});

describe("pendingPictures", () => {
  const file = new File(["x"], "a.png", { type: "image/png" });
  const items: PendingAttachment[] = [
    { localId: "1", name: "a.png", size: 1, isImage: true, status: "uploading", previewUrl: "blob:a", file },
    { localId: "2", name: "b.pdf", size: 1, isImage: false, status: "done" },
    {
      localId: "3",
      name: "c.png",
      size: 1,
      isImage: true,
      status: "done",
      previewUrl: "http://h/c",
      thumbnailUrl: "http://h/c/t",
      spec: { id: "c", filename: "c.png", mime: "image/png", size: 1, kind: "image", width: 8, height: 4 },
    },
  ];

  it("keeps the pictures, uploaded or not, under their local ids", () => {
    const pictures = pendingPictures(items);
    expect(pictures.map((picture) => picture.key)).toEqual(["1", "3"]);
    expect(pictures[0]).toMatchObject({ url: "blob:a", previewUrl: "blob:a", file });
    expect(pictures[1]).toMatchObject({ url: "http://h/c", thumbnailUrl: "http://h/c/t", width: 8, height: 4 });
  });
});

describe("moving", () => {
  it("keeps to the list and never wraps", () => {
    expect(clampIndex(-1, 3)).toBe(0);
    expect(clampIndex(1, 3)).toBe(1);
    expect(clampIndex(3, 3)).toBe(2);
    expect(clampIndex(1, 0)).toBe(0);
  });

  it("loads the shown picture and its neighbours only", () => {
    expect(loadedIndexes(0, 1)).toEqual([0]);
    expect(loadedIndexes(0, 12)).toEqual([0, 1]);
    expect(loadedIndexes(5, 12)).toEqual([5, 6, 4]);
    expect(loadedIndexes(11, 12)).toEqual([11, 10]);
  });
});

// As on a client whose scrollbars take no room.
const fitted = (natural: { width: number; height: number }) => fitPicture(natural, phone, phone.width);

describe("fitPicture", () => {
  it("never enlarges past the picture's own pixels", () => {
    expect(fitted({ width: 48, height: 48 })).toEqual({ width: 48, height: 48, tall: false });
  });

  it("contains a picture in the stage", () => {
    expect(fitted({ width: 1400, height: 800 })).toMatchObject({ width: 393, tall: false });
    expect(fitted({ width: 780, height: 1688 }).height).toBe(640);
  });

  it("contains a very wide one", () => {
    const fit = fitted({ width: 2400, height: 240 });
    expect(fit.tall).toBe(false);
    expect(fit.width).toBe(393);
    expect(fit.height).toBeCloseTo(39.3);
  });

  it("gives a very tall one only the width beside its scrollbar", () => {
    expect(fitPicture({ width: 800, height: 4800 }, phone, 382)).toEqual({ width: 382, height: 2292, tall: true });
    expect(fitPicture({ width: 1400, height: 800 }, phone, 382).width).toBe(393);
  });

  it("fills the width with a very tall one, which scrolls", () => {
    const fit = fitted({ width: 800, height: 4800 });
    expect(fit).toEqual({ width: 393, height: 2358, tall: true });
  });

  it("does not fill the width past a tall picture's own width", () => {
    expect(fitPicture({ width: 300, height: 2000 }, { width: 1200, height: 700 }, 1200)).toMatchObject({ width: 300, tall: true });
  });

  it("leaves a tall picture whole while it fits the height", () => {
    expect(fitted({ width: 20, height: 400 })).toEqual({ width: 20, height: 400, tall: false });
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
  const fit = fitted(natural);

  it("is bounded by the fitted box below and twice the picture's pixels above", () => {
    expect(clampZoom(0.5, natural, fit)).toBe(1);
    expect(clampZoom(2, natural, fit)).toBe(2);
    expect(clampZoom(100, natural, fit)).toBeCloseTo((2 * 1400) / 393);
    const tiny = { width: 48, height: 48 };
    expect(clampZoom(100, tiny, tiny)).toBe(4);
  });

  it("taps to the picture's own pixels, at least twice", () => {
    expect(tapZoom(natural, fit)).toBeCloseTo(1400 / 393);
    expect(tapZoom({ width: 48, height: 48 }, { width: 48, height: 48 })).toBe(2);
  });

  const steps = (from: number, direction: 1 | -1, count: number) => {
    const levels = [from];
    while (levels.length <= count) levels.push(stepZoom(levels[levels.length - 1], direction, natural, fit));
    return levels.slice(1).map((level) => Math.round(level * 100) / 100);
  };

  it("steps by key, stopping where a tap does, between the fit and the limit", () => {
    expect(steps(1, 1, 6)).toEqual([1.5, 2.25, 3.38, 3.56, 5.34, 7.12]);
    expect(steps(clampZoom(100, natural, fit), -1, 5)).toEqual([4.75, 3.56, 2.37, 1.58, 1]);
  });

  it("does not snap back to a level it is already on", () => {
    const click = tapZoom(natural, fit);
    expect(stepZoom(click - 0.001, 1, natural, fit)).toBeCloseTo(click * 1.5, 1);
    expect(stepZoom(1.004, -1, natural, fit)).toBe(1);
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

  it("zooms about the same point of a panned picture", () => {
    const scroll = zoomScroll({ fit, stage: phone, from: 2, to: 3, scroll: { x: 100, y: 0 }, focal: { x: 100, y: 320 } });
    expect(scroll.x).toBeCloseTo(200);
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

describe("inboxPictures", () => {
  const ref = (session_id: string, attachment_id: string, kind: "image" | "file" | null = "image") => ({
    session_id,
    attachment_id,
    filename: `${attachment_id}.png`,
    kind,
    width: 20,
    height: 10,
  });

  it("draws the pictures of several sessions, in order, each from its own", () => {
    const entries = [
      { key: "b1", ref: ref("s1", "a") },
      { key: "b2", ref: ref("s2", "f", "file") },
      { key: "b3", ref: ref("s2", "c") },
      { key: "b4", ref: ref("s2", "d", null) },
    ];
    const pictures = inboxPictures(entries, "http://h", "t");
    expect(pictures.map((picture) => picture.key)).toEqual(["b1", "b3"]);
    expect(pictures.map((picture) => picture.url)).toEqual([
      "http://h/api/sessions/s1/attachments/a?token=t",
      "http://h/api/sessions/s2/attachments/c?token=t",
    ]);
    expect(pictures[0]).toMatchObject({ name: "a.png", width: 20, height: 10 });
  });

  it("tells two places that hold one attachment apart", () => {
    const entries = [
      { key: "b1", ref: ref("s1", "a") },
      { key: "b2", ref: ref("s1", "a") },
    ];
    expect(inboxPictures(entries, "h", "t").map((picture) => picture.key)).toEqual(["b1", "b2"]);
  });

  it("names a ref without a filename by its id", () => {
    const entries = [{ key: "b1", ref: { session_id: "s", attachment_id: "a", kind: "image" as const } }];
    expect(inboxPictures(entries, "h", "t")[0].name).toBe("a");
  });
});

describe("markdownPictureName", () => {
  it("takes the file the source names, else the picture's text", () => {
    expect(markdownPictureName("./out/chart.png?v=2", "a chart")).toBe("chart.png");
    expect(markdownPictureName("http://h/api/sessions/s/attachments/abc123?token=t", "a chart")).toBe("a chart");
    expect(markdownPictureName("data:image/png;base64,AAAA", "")).toBe("picture");
  });
});

describe("hasWandered", () => {
  it("allows a press to drift by 10px", () => {
    expect(hasWandered({ x: 100, y: 100 }, { x: 106, y: 108 })).toBe(false);
    expect(hasWandered({ x: 100, y: 100 }, { x: 111, y: 100 })).toBe(true);
  });
});

describe("pressCloses", () => {
  const beside = (x = 100, y = 100) => ({ x, y, beside: true });
  const kept = (x = 100, y = 100) => ({ x, y, beside: false });

  it("closes for a press that begins and ends beside the picture", () => {
    expect(pressCloses(beside(), beside(106, 104))).toBe(true);
  });

  it("stays for a press that begins or ends on the picture, a control or text", () => {
    expect(pressCloses(kept(), beside())).toBe(false);
    expect(pressCloses(beside(), kept())).toBe(false);
  });

  it("stays for a drag, and where either end is missing", () => {
    expect(pressCloses(beside(), beside(100, 140))).toBe(false);
    expect(pressCloses(null, beside())).toBe(false);
    expect(pressCloses(beside(), null)).toBe(false);
  });
});
