// The size of each picture in the transcript, from its size and where it stands. Everything here is
// known before the picture loads, so its place is right in the first paint.

import type { ThumbnailSize } from "../api";
import { pictureSize, TALL_RATIO, WIDE_RATIO, type Size } from "../pictures";

// Where a picture stands: sent by an agent, attached by the human, or opened by an agent in a tool call.
export type PicturePlace = "agent" | "user" | "tool";

export const PICTURE_GAP = 6;
// A picture smaller than this both ways keeps its size in the middle of a tile of this side, as does
// one whose shown part is drawn that small.
const PICTURE_TILE = 72;
// No box is narrower or lower: a touch target.
const BOX_MIN = 44;
const GRID_SHOWN = 9;
// The side of the square a picture of unknown size stands in, where its place allows. Alone it shows
// whole there; in a grid its square is cut like its neighbours'.
const UNKNOWN_SIDE = 240;
const THUMBNAIL_SIZES: readonly ThumbnailSize[] = [256, 640, 1280];

export interface PictureRoom {
  // The tallest and widest a single picture stands, in CSS px.
  maxHeight: number;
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
      return { maxHeight: phone ? 340 : 280, maxWidth: phone ? Infinity : 600, gridSide: phone ? 114 : 150, share: 1 };
    case "user":
      return { maxHeight: 240, maxWidth: Infinity, gridSide: phone ? 114 : 150, share: phone ? 0.85 : 0.6 };
    case "tool":
      return { maxHeight: phone ? 120 : 130, maxWidth: 400, gridSide: phone ? 80 : 96, share: 1 };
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

// The box of a picture that stands alone. It is never enlarged, never past its place's height or width.
export function pictureBox(natural: Size | null, place: PicturePlace, phone: boolean): PictureBox {
  const { maxHeight, maxWidth } = pictureRoom(place, phone);
  const whole = { width: 1, height: 1 };
  if (!natural) {
    const side = Math.min(UNKNOWN_SIDE, maxHeight);
    return { width: side, height: side, image: whole, cut: false };
  }
  if (natural.width < PICTURE_TILE && natural.height < PICTURE_TILE) {
    const image = { width: natural.width / PICTURE_TILE, height: natural.height / PICTURE_TILE };
    return { width: PICTURE_TILE, height: PICTURE_TILE, image, cut: false };
  }
  const part = shownPart(natural);
  const scale = Math.min(1, maxHeight / part.height, maxWidth / part.width);
  const drawn = { width: part.width * scale, height: part.height * scale };
  const floor = drawn.width < PICTURE_TILE && drawn.height < PICTURE_TILE ? PICTURE_TILE : BOX_MIN;
  const width = Math.max(drawn.width, floor);
  const height = Math.max(drawn.height, floor);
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

// How wide what a message's pictures stand in is, one's box or the grid of several, in CSS px.
export function picturesWidth(pictures: readonly { width?: number | null; height?: number | null }[], place: PicturePlace, phone: boolean): number {
  return pictures.length === 1 ? pictureBox(pictureSize(pictures[0]), place, phone).width : pictureGrid(pictures.length, place, phone).width;
}

// The smallest thumbnail that stays sharp where it covers `cover` (CSS px) on a screen of `density`
// device pixels to one. A thumbnail has its picture's shown ratio, and the size asked for is its
// longest side. A picture of unknown size may be as wide as a thumbnail shows.
export function thumbnailSize(cover: Size, natural: Size | null, density: number): ThumbnailSize {
  const part = natural ? shownPart(natural) : null;
  const ratio = part ? part.width / part.height : WIDE_RATIO;
  return smallestThumbnail(density * Math.max(cover.width * Math.max(1, 1 / ratio), cover.height * Math.max(1, ratio)));
}

// The smallest thumbnail that stays sharp drawn whole in a square of `side` CSS px, whatever its shape:
// its longest side is the one the square holds.
export function wholeThumbnailSize(side: number, density: number): ThumbnailSize {
  return smallestThumbnail(density * side);
}

// Rounding must not take a picture that a thumbnail just covers to the next one.
function smallestThumbnail(longest: number): ThumbnailSize {
  return THUMBNAIL_SIZES.find((size) => size >= longest - 0.5) ?? 1280;
}
