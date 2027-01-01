// The logic of the picture viewer and the message box's picture tiles.

import { attachmentThumbnailUrl, attachmentUrl, type ThumbnailSize } from "./api";
import type { PendingAttachment } from "./hooks/useAttachments";
import type { AttachmentSpec, InboxAttachmentRef } from "./types";

export interface Picture {
  // Stable while the list is shown.
  key: string;
  name: string;
  // The original.
  url: string;
  // A small version: the strip's image, and the preview where there is no `previewUrl`. Absent or 404,
  // the original stands in.
  thumbnailUrl?: string;
  // What the caller already shows, drawn while the original loads.
  previewUrl?: string;
  // Pixels as displayed; absent where unknown.
  width?: number | null;
  height?: number | null;
  caption?: string;
  // The original's bytes, where the caller holds them.
  file?: File;
}

// What of an attachment's spec it takes to draw it as a picture.
export type PictureSpec = Pick<AttachmentSpec, "id" | "filename" | "kind" | "width" | "height">;

// The strip cuts a square out of the thumbnail's short side. At 256 that is too small for a wide
// picture, which one of unknown size may be.
const stripSize = ({ width, height }: PictureSpec): ThumbnailSize => (width && height && width <= 2 * height ? 256 : 640);

export function attachmentPictures(
  specs: readonly PictureSpec[],
  host: string,
  token: string,
  sessionId: string,
): Picture[] {
  return specs
    .filter((spec) => spec.kind === "image")
    .map((spec) => ({
      key: spec.id,
      name: spec.filename,
      url: attachmentUrl(host, token, sessionId, spec.id),
      thumbnailUrl: attachmentThumbnailUrl(host, token, sessionId, spec.id, stripSize(spec)),
      width: spec.width,
      height: spec.height,
    }));
}

export function refSpec(ref: InboxAttachmentRef): PictureSpec {
  return {
    id: ref.attachment_id,
    filename: ref.filename ?? ref.attachment_id,
    kind: ref.kind ?? "file",
    width: ref.width,
    height: ref.height,
  };
}

// The pictures among inbox refs, each from its own session, in order. `key` tells apart two places
// that hold one attachment, as two blocks of an item can.
export function inboxPictures(entries: readonly { key: string; ref: InboxAttachmentRef }[], host: string, token: string): Picture[] {
  return entries.flatMap(({ key, ref }) =>
    attachmentPictures([refSpec(ref)], host, token, ref.session_id).map((picture) => ({ ...picture, key })),
  );
}

// What a Markdown picture is called: the file its source names, else its text.
export function markdownPictureName(src: string, alt: string | undefined): string {
  const path = src.startsWith("data:") ? "" : src.split(/[?#]/)[0];
  const last = path.slice(path.lastIndexOf("/") + 1);
  if (/\.[a-z0-9]+$/i.test(last)) return last;
  return alt?.trim() || "picture";
}

// The message box's pictures, uploaded or not.
export function pendingPictures(items: readonly PendingAttachment[]): Picture[] {
  return items.flatMap((item) =>
    item.isImage && item.previewUrl
      ? [
          {
            key: item.localId,
            name: item.name,
            url: item.previewUrl,
            previewUrl: item.previewUrl,
            thumbnailUrl: item.thumbnailUrl,
            width: item.spec?.width,
            height: item.spec?.height,
            file: item.file,
          },
        ]
      : [],
  );
}

export function clampIndex(index: number, count: number): number {
  return Math.min(Math.max(index, 0), Math.max(count - 1, 0));
}

// The slides that hold an image: the one shown, then its neighbours.
export function loadedIndexes(index: number, count: number): number[] {
  return [index, index + 1, index - 1].filter((at) => at >= 0 && at < count);
}

export interface Size {
  width: number;
  height: number;
}

// The bounds a thumbnail keeps a picture's ratio within: beyond them it holds only the start.
export const TALL_RATIO = 0.42;
export const WIDE_RATIO = 5;
// How far a rounded thumbnail's ratio sits from a bound.
const BOUND_SLACK = 0.03;

export function pictureSize(value: { width?: number | null; height?: number | null }): Size | null {
  const { width, height } = value;
  return width && height && width > 0 && height > 0 ? { width, height } : null;
}

export function sitsAtBound({ width, height }: Size): boolean {
  const ratio = width / height;
  return [TALL_RATIO, WIDE_RATIO].some((bound) => Math.abs(ratio / bound - 1) <= BOUND_SLACK);
}

// The size a picture's box is worked out from: what the caller knows, else the loaded original, else
// the preview. A preview at a thumbnail's bound may be a cut, which says nothing about the whole picture.
export function sizeForFit(known: Size | null, full: Size | null, preview: Size | null): Size | null {
  return known ?? full ?? (preview && !sitsAtBound(preview) ? preview : null);
}

export interface Fit extends Size {
  // A very tall picture fills the width and scrolls from its top.
  tall: boolean;
}

// The box of a picture on the stage before any zoom: never past its own pixels. A very tall one scrolls,
// so it takes `beside`, the width its scrollbar leaves.
export function fitPicture(natural: Size, stage: Size, beside: number): Fit {
  const ratio = natural.width / natural.height;
  if (ratio < TALL_RATIO && natural.height > stage.height) {
    const width = Math.min(natural.width, beside);
    return { width, height: width / ratio, tall: true };
  }
  const scale = Math.min(1, stage.width / natural.width, stage.height / natural.height);
  return { width: natural.width * scale, height: natural.height * scale, tall: false };
}

// Zoom is a multiple of the fitted box; it reaches at least twice the picture's own pixels.
export function clampZoom(zoom: number, natural: Size, fit: Size): number {
  return Math.min(Math.max(zoom, 1), Math.max(4, (2 * natural.width) / fit.width));
}

// Where a double tap or a click takes the zoom: to the picture's own pixels, at least twice.
export function tapZoom(natural: Size, fit: Size): number {
  return Math.max(2, natural.width / fit.width);
}

const ZOOM_STEP = 1.5;
// Zoom levels closer than this are one.
const SAME_ZOOM = 0.01;
// A step out that lands under this goes on to the fit, which it all but looks like.
const NEAR_FIT = 1.2;

// Where a zoom key takes the zoom: a step in (1) or out (-1), stopping where a click does.
export function stepZoom(zoom: number, direction: 1 | -1, natural: Size, fit: Size): number {
  const next = clampZoom(zoom * ZOOM_STEP ** direction, natural, fit);
  if (next < NEAR_FIT) return 1;
  const click = tapZoom(natural, fit);
  const passes = Math.abs(zoom - click) >= SAME_ZOOM && (zoom - click) * (next - click) < 0;
  return passes || Math.abs(next - click) < SAME_ZOOM ? click : next;
}

export interface Point {
  x: number;
  y: number;
}

interface Zoom {
  // The fitted box, at zoom 1.
  fit: Size;
  stage: Size;
  from: number;
  to: number;
  // Where the box's scroller sits.
  scroll: Point;
  // The point of the stage that stays over the same part of the picture.
  focal: Point;
}

// The scroll offsets after a zoom. A picture smaller than the stage along an axis is centred on it.
export function zoomScroll({ fit, stage, from, to, scroll, focal }: Zoom): Point {
  const along = (size: number, room: number, offset: number, at: number) => {
    const margin = (zoom: number) => Math.max(0, (room - size * zoom) / 2);
    const inside = (offset + at - margin(from)) / from;
    return Math.min(Math.max(inside * to + margin(to) - at, 0), Math.max(0, size * to - room));
  };
  return {
    x: along(fit.width, stage.width, scroll.x, focal.x),
    y: along(fit.height, stage.height, scroll.y, focal.y),
  };
}

export interface TileFit {
  fit: "cover" | "none";
  position: string;
}

// How a picture sits on a square tile: cut to it from its start, or, where it is smaller than the tile
// along an axis, at its own size.
export function tileFit(natural: Size | null, side: number): TileFit {
  if (!natural || (natural.width >= side && natural.height >= side)) return { fit: "cover", position: "left top" };
  const x = natural.width >= side ? "left" : "center";
  const y = natural.height >= side ? "top" : "center";
  return { fit: "none", position: `${x} ${y}` };
}

export interface Tap extends Point {
  at: number;
}

export const DOUBLE_TAP_MS = 300;
const DOUBLE_TAP_SLOP = 30;

const PRESS_SLOP = 10;

// Whether a finger or pointer has gone too far from where it went down to be a press.
export function hasWandered(from: Point, at: Point): boolean {
  return Math.hypot(at.x - from.x, at.y - from.y) > PRESS_SLOP;
}

// Where a press began or ended, and whether that is beside everything: not the picture, a control
// or text.
export interface PressPoint extends Point {
  beside: boolean;
}

// Whether a press and its release close the viewer: both beside, with no drag between them.
export function pressCloses(down: PressPoint | null, up: PressPoint | null): boolean {
  return down !== null && up !== null && down.beside && up.beside && !hasWandered(down, up);
}

export function isDoubleTap(previous: Tap | null, next: Tap): boolean {
  return (
    previous !== null &&
    next.at - previous.at <= DOUBLE_TAP_MS &&
    Math.hypot(next.x - previous.x, next.y - previous.y) <= DOUBLE_TAP_SLOP
  );
}

// What a touch drag is, by its first movement: a swipe down to close, or the browser's own scroll.
// It is decided at once, since refusing a later move cannot stop a scroll that has begun.
export function isDismissDrag(dx: number, dy: number): boolean {
  return dy > 0 && dy > Math.abs(dx);
}

const DISMISS_DISTANCE = 90;
const FLING_DISTANCE = 30;
const FLING_SPEED = 0.5;

// Whether a swipe down let go closes the viewer; `speed` is in pixels per millisecond.
export function dismisses(distance: number, speed: number): boolean {
  return distance > DISMISS_DISTANCE || (distance > FLING_DISTANCE && speed > FLING_SPEED);
}
