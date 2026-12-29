"use client";

import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";

import { dismisses, isDismissDrag } from "@waypoint/web-core/pictures";

// A touch swipe down on the element closes: `blocked` says when the drag is the picture's own (zoomed,
// or a tall one not at its top). Returns how far the element is dragged.
export function useSwipeDismiss(target: RefObject<HTMLElement | null>, blocked: () => boolean, onDismiss: () => void): number {
  const [drag, setDrag] = useState(0);
  const latest = useRef({ blocked, onDismiss });
  useLayoutEffect(() => {
    latest.current = { blocked, onDismiss };
  });

  useEffect(() => {
    const element = target.current;
    if (!element) return;
    let from: { x: number; y: number; at: number } | null = null;
    // Decided by the first movement; see `isDismissDrag`.
    let closing: boolean | null = null;
    let distance = 0;
    const reset = () => {
      from = null;
      closing = null;
      distance = 0;
      setDrag(0);
    };
    const start = (event: TouchEvent) => {
      reset();
      if (event.touches.length !== 1 || latest.current.blocked()) return;
      from = { x: event.touches[0].clientX, y: event.touches[0].clientY, at: event.timeStamp };
    };
    const move = (event: TouchEvent) => {
      if (!from) return;
      if (event.touches.length !== 1) return reset();
      const dx = event.touches[0].clientX - from.x;
      const dy = event.touches[0].clientY - from.y;
      if (closing === null) {
        if (dx === 0 && dy === 0) return;
        closing = event.cancelable && isDismissDrag(dx, dy);
      }
      if (!closing) return;
      if (event.cancelable) event.preventDefault();
      distance = Math.max(0, dy);
      setDrag(distance);
    };
    const end = (event: TouchEvent) => {
      const close = from !== null && closing === true && dismisses(distance, distance / Math.max(1, event.timeStamp - from.at));
      reset();
      // Inside the touch event, so the focus goes back with the keyboard.
      if (close) latest.current.onDismiss();
    };
    element.addEventListener("touchstart", start, { passive: true });
    element.addEventListener("touchmove", move, { passive: false });
    element.addEventListener("touchend", end);
    element.addEventListener("touchcancel", reset);
    return () => {
      element.removeEventListener("touchstart", start);
      element.removeEventListener("touchmove", move);
      element.removeEventListener("touchend", end);
      element.removeEventListener("touchcancel", reset);
    };
  }, [target]);

  return drag;
}
