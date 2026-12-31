// The rules of a sideways drag on a row or a message: whether it may start, when it becomes a
// swipe, how far it carries and whether letting go acts.

// Movement before a drag is told apart from a tap.
export const SWIPE_SLOP = 8;
// A drag starting this close to the side of the screen is the system's back or forward.
export const SWIPE_EDGE = 24;
// A finger held this long before it moves is a long press, which selects text.
export const SWIPE_HOLD_MS = 450;

export interface SwipeStart {
  pointerType: string;
  // Where the finger lands, across the screen.
  x: number;
  width: number;
  selecting: boolean;
  scrollsSideways: boolean;
}

// Whether a finger landing so may become a swipe on a message; a mouse never does.
export function mayStartSwipe({ pointerType, x, width, selecting, scrollsSideways }: SwipeStart): boolean {
  return pointerType !== "mouse" && !selecting && !scrollsSideways && x >= SWIPE_EDGE && x <= width - SWIPE_EDGE;
}

// Whether a press that had been held for ``heldMs`` when it moved is a long press, which is no
// swipe. Without ``holdMs`` any press may become one.
export function isLongPress(heldMs: number, holdMs: number | undefined): boolean {
  return holdMs !== undefined && heldMs > holdMs;
}

// What a drag has become, ``null`` while it is too short to tell. It is a swipe once it has gone
// ``lean`` times further sideways than up or down.
export function swipeAxis(dx: number, dy: number, lean = 1): "swipe" | "scroll" | null {
  if (Math.abs(dx) < SWIPE_SLOP && Math.abs(dy) < SWIPE_SLOP) return null;
  return Math.abs(dx) > Math.abs(dy) * lean ? "swipe" : "scroll";
}

// How far the row follows a swipe: leftward only, and no further than ``limit``.
export function swipeOffset(dx: number, limit: number): number {
  return Math.max(-limit, Math.min(0, dx));
}

export function swipePassed(offset: number, threshold: number): boolean {
  return -offset >= threshold;
}
