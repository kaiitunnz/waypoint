"use client";

import { useRef, useState, type PointerEvent } from "react";

import { isLongPress, swipeAxis, swipeOffset, swipePassed } from "../swipe";

// Releasing past this leftward distance acts.
const SWIPE_THRESHOLD = 96;

interface SwipeOptions {
  disabled?: boolean;
  onAction: () => void;
  threshold?: number;
  // How far the row follows the finger.
  limit?: number;
  // How many times further sideways than up or down a drag must go to be a swipe.
  lean?: number;
  // Whether a press may become a swipe; without it any may.
  mayStart?: (event: PointerEvent<Element>) => boolean;
  // A press held longer than this before it moves is a long press, not a swipe.
  holdMs?: number;
}

// A left swipe (touch or mouse drag) on a row or a message. Vertical drags are left to
// scrolling, so what takes it has `touch-action: pan-y`.
export function useSwipeAction({ disabled = false, onAction, threshold = SWIPE_THRESHOLD, limit = threshold * 1.6, lean, mayStart, holdMs }: SwipeOptions) {
  const [offset, setOffset] = useState(0);
  const [swiping, setSwiping] = useState(false);
  const start = useRef<{ x: number; y: number; at: number } | null>(null);
  const axis = useRef<"none" | "horiz" | "vert">("none");
  const offsetRef = useRef(0);
  const dragged = useRef(false);

  function move(value: number) {
    offsetRef.current = value;
    setOffset(value);
  }

  function onPointerDown(event: PointerEvent<Element>) {
    // A press that may not start leaves nothing of the one before.
    start.current = null;
    axis.current = "none";
    dragged.current = false;
    if (disabled) return;
    if (event.pointerType === "mouse" && event.button !== 0) return;
    if (mayStart && !mayStart(event)) return;
    start.current = { x: event.clientX, y: event.clientY, at: event.timeStamp };
  }

  function onPointerMove(event: PointerEvent<Element>) {
    if (!start.current) return;
    const dx = event.clientX - start.current.x;
    const dy = event.clientY - start.current.y;
    if (axis.current === "none") {
      const found = swipeAxis(dx, dy, lean);
      if (found === null) return;
      const held = isLongPress(event.timeStamp - start.current.at, holdMs);
      axis.current = found === "swipe" && !held ? "horiz" : "vert";
      if (axis.current === "horiz") {
        setSwiping(true);
        event.currentTarget.setPointerCapture?.(event.pointerId);
      }
    }
    if (axis.current !== "horiz") return;
    dragged.current = true;
    move(swipeOffset(dx, limit));
  }

  function finish() {
    if (axis.current === "horiz") {
      setSwiping(false);
      const passed = swipePassed(offsetRef.current, threshold);
      move(0);
      if (passed) onAction();
    }
    start.current = null;
    axis.current = "none";
  }

  // True when the click that follows a drag should be ignored.
  function consumeClick(): boolean {
    if (!dragged.current) return false;
    dragged.current = false;
    return true;
  }

  return {
    offset,
    swiping,
    consumeClick,
    handlers: { onPointerDown, onPointerMove, onPointerUp: finish, onPointerCancel: finish },
  };
}
