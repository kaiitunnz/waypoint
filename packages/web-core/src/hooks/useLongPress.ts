"use client";

import { useCallback, useEffect, useRef, type MouseEvent, type PointerEvent, type TouchEvent } from "react";

import { HOLD_MS } from "./useHoldMenu";

// A finger that drifts further than this is scrolling, not pressing.
const SLOP_PX = 10;

// Whether a lifting finger is still on the element it went down on.
function liftedOn(event: TouchEvent): boolean {
  const { clientX, clientY } = event.changedTouches[0];
  const box = event.currentTarget.getBoundingClientRect();
  return clientX >= box.left && clientX <= box.right && clientY >= box.top && clientY <= box.bottom;
}

// A held touch on an element; the release that ends it does nothing, and a tap is left alone.
// `onEnd` runs once for a press that fired: `lifted` is true when the finger lifts on the element,
// false when it slid off first or the touch was taken over.
export function useLongPress(onLongPress: (element: Element) => void, onEnd?: (lifted: boolean) => void) {
  const timer = useRef<number | null>(null);
  const origin = useRef<{ x: number; y: number } | null>(null);
  const pressed = useRef(false);
  // A press that fired and has not reported its end.
  const unended = useRef(false);

  const takenOver = () => {
    if (!unended.current) return;
    unended.current = false;
    onEnd?.(false);
  };

  const cancel = useCallback(() => {
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = null;
  }, []);
  useEffect(() => cancel, [cancel]);

  return {
    onPointerDown: (event: PointerEvent) => {
      pressed.current = false;
      unended.current = false;
      if (event.pointerType !== "touch") return;
      cancel();
      origin.current = { x: event.clientX, y: event.clientY };
      const element = event.currentTarget;
      timer.current = window.setTimeout(() => {
        timer.current = null;
        pressed.current = true;
        unended.current = true;
        onLongPress(element);
      }, HOLD_MS);
    },
    onPointerMove: (event: PointerEvent) => {
      const from = origin.current;
      if (timer.current !== null && from && Math.hypot(event.clientX - from.x, event.clientY - from.y) > SLOP_PX) cancel();
    },
    onPointerUp: cancel,
    // A scroll that takes the touch over cancels the pointer.
    onPointerCancel: () => {
      cancel();
      takenOver();
    },
    onTouchCancel: takenOver,
    // Refusing the release stops its mouse events and click, which would otherwise
    // land on a sheet opened under the finger.
    onTouchEnd: (event: TouchEvent) => {
      if (!pressed.current) return;
      pressed.current = false;
      if (event.cancelable) event.preventDefault();
      if (!unended.current) return;
      unended.current = false;
      if (onEnd) onEnd(liftedOn(event));
    },
    onClickCapture: (event: MouseEvent) => {
      if (!pressed.current) return;
      pressed.current = false;
      event.preventDefault();
      event.stopPropagation();
    },
    // A held touch would open the system's menu.
    onContextMenu: (event: MouseEvent) => {
      if (pressed.current || timer.current !== null) event.preventDefault();
    },
  };
}
