import { describe, expect, it } from "vitest";

import type { Size } from "../pictures";
import { boxLimit, captionLineWidth, gridLimit, pictureBox, pictureGrid, pictureRoom, squareImageMax, squareLimit, thumbnailSize, type PicturePlace, type WidthLimit } from "./pictureLayout";

const PLACES: PicturePlace[] = ["agent", "user", "tool"];
const DEVICES = [true, false];
const size = (width: number, height: number): Size => ({ width, height });

// The picture as drawn, in CSS px.
const drawn = (box: ReturnType<typeof pictureBox>) => size(box.width * box.image.width, box.height * box.image.height);

// The width a limit leaves in a window of `height` px.
const within = ({ px, windows, plus }: WidthLimit, height: number) => Math.min(px, windows * height + plus);

describe("a picture's room", () => {
  it("is each place's numbers, on a phone and a computer", () => {
    expect([pictureRoom("agent", true), pictureRoom("agent", false)]).toEqual([
      { maxHeight: 240, maxWidth: Infinity, gridSide: 114, share: 1 },
      { maxHeight: 280, maxWidth: 600, gridSide: 150, share: 1 },
    ]);
    expect([pictureRoom("user", true), pictureRoom("user", false)]).toEqual([
      { maxHeight: 240, maxWidth: Infinity, gridSide: 114, share: 0.85 },
      { maxHeight: 240, maxWidth: Infinity, gridSide: 150, share: 0.6 },
    ]);
    expect([pictureRoom("tool", true), pictureRoom("tool", false)]).toEqual([
      { maxHeight: 120, maxWidth: 400, gridSide: 80, share: 1 },
      { maxHeight: 130, maxWidth: 400, gridSide: 96, share: 1 },
    ]);
  });
});

describe("a single picture's box", () => {
  const shapes: [string, Size | null][] = [
    ["1 by 10,000", size(1, 10_000)],
    ["10,000 by 1", size(10_000, 1)],
    ["16 by 16", size(16, 16)],
    ["71 by 400", size(71, 400)],
    ["400 by 71", size(400, 71)],
    ["10 by 70", size(10, 70)],
    ["70 by 10", size(70, 10)],
    ["60 by 100", size(60, 100)],
    ["100 by 200", size(100, 200)],
    ["100 by 400", size(100, 400)],
    ["750 by 1000", size(750, 1000)],
    ["740 by 1000", size(740, 1000)],
    ["1440 by 900", size(1440, 900)],
    ["786 by 1704", size(786, 1704)],
    ["1200 by 1200", size(1200, 1200)],
    ["300 by 200", size(300, 200)],
    ["no size", null],
  ];

  it.each(shapes)("holds its limits for %s, in every place and on both devices", (_name, natural) => {
    for (const place of PLACES) {
      for (const phone of DEVICES) {
        const box = pictureBox(natural, place, phone);
        const picture = drawn(box);
        expect(box.height).toBeLessThanOrEqual(Math.max(pictureRoom(place, phone).maxHeight, 72) + 1e-9);
        expect(box.width).toBeLessThanOrEqual(Math.max(pictureRoom(place, phone).maxWidth, 72) + 1e-9);
        expect(box.width).toBeGreaterThanOrEqual(44 - 1e-9);
        expect(box.height).toBeGreaterThanOrEqual(44 - 1e-9);
        expect(box.image.width).toBeLessThanOrEqual(1 + 1e-9);
        expect(box.image.height).toBeLessThanOrEqual(1 + 1e-9);
        if (natural) {
          // Never enlarged: what is drawn is no bigger than the picture's own pixels.
          expect(picture.width).toBeLessThanOrEqual(natural.width + 1e-9);
          expect(picture.height).toBeLessThanOrEqual(natural.height + 1e-9);
          // Never stretched: the shown part is drawn at one scale, and only a narrow one loses its foot.
          const shown = size(Math.min(natural.width, natural.height * 5), Math.min(natural.height, natural.width / 0.42));
          const scale = picture.width / shown.width;
          expect(picture.height).toBeLessThanOrEqual(shown.height * scale + 1e-9);
          if (natural.width / natural.height >= 0.75) expect(picture.height).toBeCloseTo(shown.height * scale, 6);
          // The mark stands exactly where the whole picture does not show.
          expect(box.cut).toBe(shown.width < natural.width || picture.height < natural.height * scale - 1e-6);
        }
      }
    }
  });

  it("is the largest that fits the height, keeping the ratio", () => {
    expect(pictureBox(size(1440, 900), "agent", true)).toMatchObject({ width: 384, height: 240, cut: false });
    expect(pictureBox(size(900, 900), "agent", false)).toMatchObject({ width: 280, height: 280, cut: false });
  });

  it("keeps within the width its place allows", () => {
    // A wide strip meets the computer's width before its height.
    const strip = pictureBox(size(1200, 230), "agent", false);
    expect(strip.width).toBeCloseTo(600, 6);
    expect(strip.height).toBeCloseTo(120, 6);
    expect(pictureBox(size(2400, 400), "tool", true).width).toBeCloseTo(400, 6);
  });

  it("does not enlarge a picture smaller than its place", () => {
    expect(pictureBox(size(300, 200), "agent", true)).toEqual({ width: 300, height: 200, image: size(1, 1), cut: false });
  });

  it("shows the start of a very tall or wide picture", () => {
    const wide = pictureBox(size(1200, 230), "agent", true);
    expect(wide).toMatchObject({ width: 1150, height: 230, cut: true });
    // At the bounds nothing is cut.
    expect(pictureBox(size(42, 100), "agent", true).cut).toBe(false);
    expect(pictureBox(size(500, 100), "agent", true).cut).toBe(false);
  });

  it("puts a picture smaller than 72 both ways at its own size in a 72 tile", () => {
    const box = pictureBox(size(48, 40), "user", true);
    expect(box).toMatchObject({ width: 72, height: 72, cut: false });
    expect(drawn(box)).toEqual(size(48, 40));
  });

  it.each([
    ["a phone screenshot from an agent, on a phone", size(786, 1704), "agent", true, 180, 240, true],
    ["a phone screenshot from an agent, on a computer", size(786, 1704), "agent", false, 210, 280, true],
    ["a phone screenshot of the human's", size(786, 1704), "user", false, 180, 240, true],
    ["a phone screenshot under a tool line, on a phone", size(786, 1704), "tool", true, 90, 120, true],
    ["a phone screenshot under a tool line, on a computer", size(786, 1704), "tool", false, 97.5, 130, true],
    ["a very long page", size(800, 4800), "agent", true, 180, 240, true],
    ["a small upright one that fits", size(100, 200), "agent", true, 100, 200, false],
    ["the same under a tool line, which it does not fit", size(100, 200), "tool", true, 90, 120, true],
    ["a small one past its thumbnail's bound", size(100, 400), "agent", true, 100, 100 / 0.42, true],
    ["one at 3:4", size(750, 1000), "agent", true, 180, 240, false],
    ["one a little narrower than 3:4", size(740, 1000), "agent", true, 180, 240, true],
  ] as const)("shows the top of an upright picture: %s", (_name, natural, place, phone, width, height, cut) => {
    const box = pictureBox(natural, place, phone);
    expect(box.width).toBeCloseTo(width, 6);
    expect(box.height).toBeCloseTo(height, 6);
    expect(box.cut).toBe(cut);
  });

  it("raises a side under 44 without enlarging the picture", () => {
    const strip = pictureBox(size(400, 20), "agent", true);
    expect(strip).toMatchObject({ width: 100, height: 44, cut: true });
    expect(drawn(strip)).toEqual(size(100, 20));
  });

  it("stands what would show smaller than 72 both ways on a 72 tile", () => {
    // The last two are under 72 both ways themselves, and still cut.
    for (const natural of [size(1, 10_000), size(10_000, 1), size(16, 400), size(10, 70), size(70, 10)]) {
      expect(pictureBox(natural, "agent", true)).toMatchObject({ width: 72, height: 72, cut: true });
    }
  });

  it("gives an unknown size a square within its place", () => {
    for (const phone of DEVICES) {
      expect(pictureBox(null, "agent", phone)).toEqual({ width: 240, height: 240, image: size(1, 1), cut: false });
      expect(pictureBox(null, "user", phone).height).toBe(240);
      expect(pictureBox(null, "tool", phone).height).toBe(pictureRoom("tool", phone).maxHeight);
    }
  });
});

describe("a grid", () => {
  it.each([
    [2, 2, 2, 0],
    [3, 3, 3, 0],
    [4, 2, 4, 0],
    [5, 3, 5, 0],
    [6, 3, 6, 0],
    [7, 3, 7, 0],
    [8, 3, 8, 0],
    [9, 3, 9, 0],
    [10, 3, 9, 1],
    [20, 3, 9, 11],
  ])("stands %i pictures in %i columns, %i shown and %i more", (count, columns, shown, more) => {
    for (const place of PLACES) {
      for (const phone of DEVICES) {
        const grid = pictureGrid(count, place, phone);
        expect(grid).toMatchObject({ columns, shown, more, side: pictureRoom(place, phone).gridSide });
        expect(grid.width).toBe(columns * grid.side + (columns - 1) * 6);
        expect(grid.width).toBeLessThanOrEqual(pictureRoom(place, phone).maxWidth);
      }
    }
  });

  it("right-aligns the short last row of the human's grid only", () => {
    expect(pictureGrid(5, "user", true).lastRow).toEqual({ index: 3, column: 2 });
    expect(pictureGrid(7, "user", true).lastRow).toEqual({ index: 6, column: 3 });
    expect(pictureGrid(8, "user", false).lastRow).toEqual({ index: 6, column: 2 });
    expect(pictureGrid(6, "user", false).lastRow).toBeNull();
    expect(pictureGrid(12, "user", false).lastRow).toBeNull();
    expect(pictureGrid(5, "agent", true).lastRow).toBeNull();
  });
});

describe("the window's height", () => {
  it("keeps a picture alone to 40% of it, keeping the box's shape", () => {
    const box = pictureBox(size(786, 1704), "agent", true);
    expect(boxLimit(box)).toEqual({ px: 180, windows: 0.3, plus: 0 });
    // A phone held sideways, then upright.
    expect(within(boxLimit(box), 393) / (box.width / box.height)).toBeCloseTo(0.4 * 393, 6);
    expect(within(boxLimit(box), 852)).toBe(180);
  });

  it("keeps a grid square to 20% of it", () => {
    for (const count of [2, 9]) {
      const grid = pictureGrid(count, "agent", true);
      const sideIn = (height: number) => (within(gridLimit(grid), height) - (grid.columns - 1) * 6) / grid.columns;
      expect(sideIn(393)).toBeCloseTo(0.2 * 393, 6);
      expect(sideIn(852)).toBe(grid.side);
      // One square on its own, as a CSS grid track takes it.
      expect(within(squareLimit(grid), 393)).toBeCloseTo(0.2 * 393, 6);
      expect(within(squareLimit(grid), 852)).toBe(grid.side);
    }
  });
});

describe("a picture in a grid square", () => {
  it("takes no more than its own size, so that a square smaller than the grid's side shows it whole", () => {
    expect(squareImageMax(size(128, 128))).toEqual(size(128, 128));
    expect(squareImageMax(size(100, 400))).toEqual(size(100, 238));
    expect(squareImageMax(size(1440, 900))).toEqual(size(1440, 900));
  });

  it("takes only the part its thumbnail holds, where it is beyond the thumbnails' bounds", () => {
    expect(squareImageMax(size(1000, 100))).toEqual(size(500, 100));
    expect(squareImageMax(size(10, 70))).toEqual(size(10, 23));
  });

  it("fills the square where the size is unknown", () => {
    expect(squareImageMax(null)).toBeNull();
    // What a browser reports for a drawing with no size of its own.
    expect(squareImageMax(size(0, 0))).toBeNull();
  });
});

describe("the line under a sent message's pictures", () => {
  it("follows its picture, whatever limits it", () => {
    expect(captionLineWidth([size(1440, 900)], false)).toEqual({ ...boxLimit(pictureBox(size(1440, 900), "agent", false)), min: 270 });
    expect(captionLineWidth([size(1440, 900)], false).px).toBe(448);
    expect(captionLineWidth([size(200, 800)], false).px).toBe(200);
  });

  it("follows its grid", () => {
    const three = [size(900, 900), size(900, 900), size(900, 900)];
    expect(captionLineWidth(three, false)).toEqual({ ...gridLimit(pictureGrid(3, "agent", false)), min: 270 });
    expect(captionLineWidth(three, false).px).toBe(462);
  });
});

describe("the thumbnail asked for", () => {
  it("is the smallest that covers the box on the screen", () => {
    expect(thumbnailSize(size(72, 72), size(48, 48), 3)).toBe(256);
    expect(thumbnailSize(size(150, 150), size(900, 900), 1)).toBe(256);
    expect(thumbnailSize(size(150, 150), size(900, 900), 2)).toBe(640);
    expect(thumbnailSize(size(544, 340), size(1440, 900), 1)).toBe(640);
    expect(thumbnailSize(size(349, 218), size(1440, 900), 3)).toBe(1280);
  });

  it("covers a square with the short side of a picture that is not square", () => {
    // A phone screenshot in a 114 square at 3 device pixels: 342 px wide, so 742 px on its long side.
    expect(thumbnailSize(size(114, 114), size(786, 1704), 3)).toBe(1280);
    expect(thumbnailSize(size(114, 114), size(1704, 786), 2)).toBe(640);
  });

  it("stays sharp in the box that shows an upright picture's top", () => {
    expect(thumbnailSize(size(180, 240), size(786, 1704), 3)).toBe(1280);
    expect(thumbnailSize(size(210, 280), size(786, 1704), 1)).toBe(640);
    expect(thumbnailSize(size(180, 240), size(800, 4800), 2)).toBe(1280);
    expect(thumbnailSize(size(90, 120), size(786, 1704), 2)).toBe(640);
  });

  it("measures a cut picture by the part its thumbnail holds", () => {
    expect(thumbnailSize(size(143, 340), size(800, 4800), 2)).toBe(1280);
    expect(thumbnailSize(size(143, 340), size(800, 4800), 1)).toBe(640);
  });

  it("covers a square even where an unknown picture is as wide as a thumbnail shows", () => {
    expect(thumbnailSize(size(240, 240), null, 1)).toBe(1280);
    expect(thumbnailSize(size(114, 114), null, 1)).toBe(640);
    expect(thumbnailSize(size(80, 80), null, 1)).toBe(640);
    expect(thumbnailSize(size(72, 72), null, 1)).toBe(640);
  });

  it("asks an unknown picture for no less than one image pixel to a CSS px", () => {
    // A 1280 thumbnail of a 5:1 picture is 256 high and covers a 150 square; a 640 one is 128.
    expect(thumbnailSize(size(150, 150), null, 0.8)).toBe(1280);
    expect(thumbnailSize(size(150, 150), size(2000, 400), 0.8)).toBe(640);
  });

  it("is at most the largest there is", () => {
    expect(thumbnailSize(size(600, 600), size(100, 100), 4)).toBe(1280);
  });
});
