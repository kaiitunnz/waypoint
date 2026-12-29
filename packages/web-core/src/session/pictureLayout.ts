// The size of each picture in the transcript, from its size and where it stands. Everything here is
// known before the picture loads, so its place is right in the first paint.

import type { ThumbnailSize } from "../api";
import { TALL_RATIO, WIDE_RATIO, type Size } from "../pictures";
import type { AttachmentSpec } from "../types";

// Where a picture stands: sent by an agent, attached by the human, or opened by an agent in a tool call.
export type PicturePlace = "agent" | "user" | "tool";

export const PICTURE_GAP = 6;
// A picture smaller than this both ways keeps its size in the middle of a tile of this side, and no
// picture's box is narrower or lower.
export const PICTURE_MIN = 72;
const GRID_SHOWN = 9;
// The side of the square a picture of unknown size stands in, where its place allows.
const UNKNOWN_SIDE = 240;
// What a picture of unknown size is taken to be when its thumbnail is chosen.
const UNKNOWN_RATIO = 16 / 9;
const THUMBNAIL_SIZES: readonly ThumbnailSize[] = [256, 640, 1280];

export interface PictureRoom {
  // The tallest a single picture stands, in CSS px.
  maxHeight: number;
  // The largest side of a square in a grid.
  gridSide: number;
  // The share of the column a picture or a grid may take.
  share: number;
}

// `phone`: a touch client with one column; every other client has the computer's room.
export function pictureRoom(place: PicturePlace, phone: boolean): PictureRoom {
  switch (place) {
    case "agent":
      return { maxHeight: phone ? 340 : 280, gridSide: phone ? 114 : 150, share: 1 };
    case "user":
      return { maxHeight: 240, gridSide: phone ? 114 : 150, share: phone ? 0.85 : 0.6 };
    case "tool":
      return { maxHeight: phone ? 120 : 130, gridSide: phone ? 80 : 96, share: 1 };
  }
}

export interface PictureBox {
  // The box in CSS px. It shrinks with a narrower column, keeping its ratio.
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

// The box of a picture that stands alone. It is never enlarged, never taller than its place allows.
export function pictureBox(natural: Size | null, place: PicturePlace, phone: boolean): PictureBox {
  const { maxHeight } = pictureRoom(place, phone);
  const whole = { width: 1, height: 1 };
  if (!natural) {
    const side = Math.min(UNKNOWN_SIDE, maxHeight);
    return { width: side, height: side, image: whole, cut: false };
  }
  if (natural.width < PICTURE_MIN && natural.height < PICTURE_MIN) {
    const image = { width: natural.width / PICTURE_MIN, height: natural.height / PICTURE_MIN };
    return { width: PICTURE_MIN, height: PICTURE_MIN, image, cut: false };
  }
  const part = shownPart(natural);
  const scale = Math.min(1, maxHeight / part.height);
  const drawn = { width: part.width * scale, height: part.height * scale };
  const width = Math.max(drawn.width, PICTURE_MIN);
  const height = Math.max(drawn.height, PICTURE_MIN);
  return {
    width,
    height,
    image: { width: drawn.width / width, height: drawn.height / height },
    cut: part.width < natural.width || part.height < natural.height,
  };
}

export interface PictureGrid {
  columns: 2 | 3;
  // How many pictures have a square, and how many more the last square stands for.
  shown: number;
  more: number;
  // A square's largest side and the grid's largest width, in CSS px.
  side: number;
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

// The smallest thumbnail that stays sharp where it covers `cover` (CSS px) on a screen of `density`
// device pixels to one. A thumbnail keeps its picture's shown ratio and its longest side.
export function thumbnailSize(cover: Size, natural: Size | null, density: number): ThumbnailSize {
  const part = natural ? shownPart(natural) : null;
  const ratio = part ? part.width / part.height : UNKNOWN_RATIO;
  const longest = density * Math.max(cover.width * Math.max(1, 1 / ratio), cover.height * Math.max(1, ratio));
  // Rounding must not take a box that a thumbnail just covers to the next one.
  return THUMBNAIL_SIZES.find((size) => size >= longest - 0.5) ?? 1280;
}

// An event's pictures, which the transcript draws as pictures, and its other files.
export function splitPictures(specs: readonly AttachmentSpec[]): { pictures: AttachmentSpec[]; files: AttachmentSpec[] } {
  return {
    pictures: specs.filter((spec) => spec.kind === "image"),
    files: specs.filter((spec) => spec.kind !== "image"),
  };
}
