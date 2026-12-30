// How large each transcript picture is drawn. Only its recorded size and its place are needed, so a
// box is right before the picture loads.

import type { ThumbnailSize } from "../api";
import { pictureSize, TALL_RATIO, WIDE_RATIO, type Size } from "../pictures";

// Where a picture stands: sent by an agent, attached by the human, or ("tool") under a tool call or
// inside a card.
export type PicturePlace = "agent" | "user" | "tool";

export const PICTURE_GAP = 6;
// What would show smaller than this both ways stands on a tile of this side, at its own size.
const PICTURE_TILE = 72;
// No box is narrower or lower: a touch target.
const BOX_MIN = 44;
// The narrowest the line of a caption and its time is, under a narrow picture.
const CAPTION_LINE_MIN = 270;
// A picture alone that is narrower than this, width over height, shows its top in a box of up to this shape.
const TOPS_BELOW = 3 / 4;
// The most of the window's height a picture alone takes, and a square of a grid.
const BOX_OF_WINDOW = 0.4;
const SQUARE_OF_WINDOW = 0.2;
const GRID_SHOWN = 9;
// The side of the square a lone picture of unknown size stands in, where its place allows.
const UNKNOWN_SIDE = 240;
const THUMBNAIL_SIZES: readonly ThumbnailSize[] = [256, 640, 1280];

export interface PictureRoom {
  // The tallest a single picture stands, in CSS px.
  maxHeight: number;
  // The widest a single picture stands, in CSS px.
  maxWidth: number;
  // The largest side of a square in a grid.
  gridSide: number;
  // The share of the column a picture or a grid may take.
  share: number;
}

// `phone`: a touch client with one column; every other client has the computer's room.
export function pictureRoom(place: PicturePlace, phone: boolean): PictureRoom {
  switch (place) {
    case "agent":
      return { maxHeight: phone ? 240 : 280, maxWidth: phone ? Infinity : 600, gridSide: phone ? 114 : 150, share: 1 };
    case "user":
      return { maxHeight: 240, maxWidth: Infinity, gridSide: phone ? 114 : 150, share: phone ? 0.85 : 0.6 };
    case "tool":
      return { maxHeight: phone ? 120 : 130, maxWidth: 400, gridSide: phone ? 80 : 96, share: 1 };
  }
}

// A lone picture's box, in CSS px. It shrinks with a narrower column, keeping its ratio.
export interface PictureBox {
  width: number;
  height: number;
  // The picture in the middle of the box, as shares of it: under 1 along a side where it is smaller.
  image: Size;
  // Only the picture's start shows: its top, or its left.
  cut: boolean;
}

// The part of a picture that shows: all of it, or the start of one beyond the thumbnails' bounds.
function shownPart({ width, height }: Size): Size {
  return { width: Math.min(width, height * WIDE_RATIO), height: Math.min(height, width / TALL_RATIO) };
}

// The box of a picture that stands alone. It is never enlarged, never past its place's height or width.
// One narrower than `TOPS_BELOW` is as wide as a box of that shape and its place's height, where it has
// the width, and shows its top.
export function pictureBox(natural: Size | null, place: PicturePlace, phone: boolean): PictureBox {
  const { maxHeight, maxWidth } = pictureRoom(place, phone);
  if (!natural) {
    const side = Math.min(UNKNOWN_SIDE, maxHeight);
    return { width: side, height: side, image: { width: 1, height: 1 }, cut: false };
  }
  const part = shownPart(natural);
  const scale = Math.min(1, maxWidth / part.width, Math.max(maxHeight / part.height, (maxHeight * TOPS_BELOW) / part.width));
  const drawn = { width: part.width * scale, height: Math.min(part.height * scale, maxHeight) };
  const floor = drawn.width < PICTURE_TILE && drawn.height < PICTURE_TILE ? PICTURE_TILE : BOX_MIN;
  const width = Math.max(drawn.width, floor);
  const height = Math.max(drawn.height, floor);
  return {
    width,
    height,
    image: { width: drawn.width / width, height: drawn.height / height },
    // Short of the whole picture by more than rounding.
    cut: part.width < natural.width || natural.height * scale - drawn.height > 1e-6,
  };
}

export interface PictureGrid {
  columns: 2 | 3;
  // How many pictures have a square.
  shown: number;
  // How many more pictures the last square stands for.
  more: number;
  // A square's largest side, in CSS px.
  side: number;
  // The grid's largest width, in CSS px.
  width: number;
  // In the human's grid, which is right-aligned: the picture that starts a short last row, and its
  // column counted from 1. Null where every row is full or the grid is left-aligned.
  lastRow: { index: number; column: number } | null;
}

// The grid of equal squares that several pictures stand in; `count` is at least 2.
export function pictureGrid(count: number, place: PicturePlace, phone: boolean): PictureGrid {
  const { gridSide } = pictureRoom(place, phone);
  const columns = count === 2 || count === 4 ? 2 : 3;
  const shown = Math.min(count, GRID_SHOWN);
  const short = shown % columns;
  return {
    columns,
    shown,
    more: count - shown,
    side: gridSide,
    width: columns * gridSide + (columns - 1) * PICTURE_GAP,
    lastRow: place === "user" && short > 0 ? { index: shown - short, column: columns - short + 1 } : null,
  };
}

// The widest a picture or a grid is drawn: `px`, and no wider than the window's height allows, which is
// `windows` of that height and `plus` px.
export interface WidthLimit {
  px: number;
  windows: number;
  plus: number;
}

export function boxLimit({ width, height }: PictureBox): WidthLimit {
  return { px: width, windows: (BOX_OF_WINDOW * width) / height, plus: 0 };
}

export function gridLimit({ columns, side, width }: PictureGrid): WidthLimit {
  return { px: width, windows: SQUARE_OF_WINDOW * columns, plus: width - columns * side };
}

export function squareLimit({ side }: PictureGrid): WidthLimit {
  return { px: side, windows: SQUARE_OF_WINDOW, plus: 0 };
}

// The most a picture takes of a grid square, in CSS px: the part of it that shows, at its own size. A
// picture that fits stands whole in the middle, and a larger one is cut past its start, whatever side the
// square has in its column. Null where the size is unknown.
export function squareImageMax(natural: Size | null): Size | null {
  if (!natural || !(natural.width > 0 && natural.height > 0)) return null;
  const part = shownPart(natural);
  // A thumbnail holds the part in whole pixels, rounded down.
  return { width: Math.floor(part.width), height: Math.floor(part.height) };
}

// The width of the line under a sent message's pictures, which holds its caption and time: that of its
// picture box or grid, and at least `min` px.
export function captionLineWidth(pictures: readonly { width?: number | null; height?: number | null }[], phone: boolean): WidthLimit & { min: number } {
  const limit = pictures.length === 1 ? boxLimit(pictureBox(pictureSize(pictures[0]), "agent", phone)) : gridLimit(pictureGrid(pictures.length, "agent", phone));
  return { ...limit, min: CAPTION_LINE_MIN };
}

// The smallest thumbnail that stays sharp where it covers `cover` (CSS px) on a screen of `density`
// device pixels to one. A thumbnail has its picture's shown ratio, and the size asked for is its
// longest side. A picture of unknown size may be as wide as a thumbnail shows. A square takes the
// thumbnail's size as that picture's, so it needs one image pixel to a CSS px at least.
export function thumbnailSize(cover: Size, natural: Size | null, density: number): ThumbnailSize {
  const part = natural ? shownPart(natural) : null;
  const ratio = part ? part.width / part.height : WIDE_RATIO;
  const pixels = part ? density : Math.max(1, density);
  const longest = pixels * Math.max(cover.width * Math.max(1, 1 / ratio), cover.height * Math.max(1, ratio));
  // Rounding must not take a box that a thumbnail just covers to the next one.
  return THUMBNAIL_SIZES.find((size) => size >= longest - 0.5) ?? 1280;
}
