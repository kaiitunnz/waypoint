"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState, type MouseEvent, type PointerEvent } from "react";
import { flushSync } from "react-dom";

import { clampZoom, isDoubleTap, stepZoom, tapZoom, zoomScroll, type Point, type Size, type Tap } from "@waypoint/web-core/pictures";

// Pixels a finger or pointer may wander and still be a press.
const PRESS_SLOP = 10;

interface ZoomOptions {
  // The picture's size and its box at the fit, once both are known.
  natural: Size | null;
  box: Size | null;
  // The room the picture is fitted to.
  stage: Size | null;
  // The slide on screen: the only one that takes gestures.
  active: boolean;
  onZoomed: (zoomed: boolean) => void;
}

// A slide's zoom, by a key, a click, or a double tap and pinch. A mouse drags a zoomed picture; the browser
// pans it under a finger (see `touch-action`). `scroller` goes on the element that scrolls it.
export function useZoom({ natural, box, stage, active, onZoomed }: ZoomOptions) {
  const scroller = useRef<HTMLDivElement>(null);
  const [zoom, setZoom] = useState(1);
  const zoomRef = useRef(1);
  const latest = useRef({ natural, box });
  useLayoutEffect(() => {
    latest.current = { natural, box };
  });

  const rest = useCallback(() => {
    zoomRef.current = 1;
    setZoom(1);
    scroller.current?.scrollTo(0, 0);
  }, []);
  // A turned screen, a slide left behind or a picture that fails starts again from the fit.
  const zoomable = box !== null;
  useEffect(() => {
    if (zoomRef.current !== 1) {
      rest();
      onZoomed(false);
    }
  }, [active, zoomable, stage?.width, stage?.height, rest, onZoomed]);

  // `at` is a point of the window, which stays over the same part of the picture.
  const zoomTo = useCallback(
    (next: number, at: Point) => {
      const element = scroller.current;
      const { natural: size, box: fit } = latest.current;
      if (!element || !size || !fit) return;
      const to = clampZoom(next, size, fit);
      const from = zoomRef.current;
      if (to === from) return;
      const rect = element.getBoundingClientRect();
      const scroll = zoomScroll({
        fit,
        // Where the picture is seen: the room beside any scrollbars.
        stage: { width: element.clientWidth, height: element.clientHeight },
        from,
        to,
        scroll: { x: element.scrollLeft, y: element.scrollTop },
        focal: { x: at.x - rect.left, y: at.y - rect.top },
      });
      zoomRef.current = to;
      // The box is drawn at its new size before the scroll is set within it.
      flushSync(() => setZoom(to));
      element.scrollLeft = scroll.x;
      element.scrollTop = scroll.y;
      onZoomed(to > 1);
    },
    [onZoomed],
  );
  const toggle = useCallback(
    (at: Point) => {
      const { natural: size, box: fit } = latest.current;
      if (size && fit) zoomTo(zoomRef.current > 1 ? 1 : tapZoom(size, fit), at);
    },
    [zoomTo],
  );

  // A key's step in (1) or out (-1), or back to the fit (0), about the middle of what is seen.
  const zoomByKey = useCallback(
    (direction: 1 | -1 | 0) => {
      const element = scroller.current;
      const { natural: size, box: fit } = latest.current;
      if (!element || !size || !fit) return;
      const rect = element.getBoundingClientRect();
      const middle = { x: rect.left + element.clientWidth / 2, y: rect.top + element.clientHeight / 2 };
      zoomTo(direction === 0 ? 1 : stepZoom(zoomRef.current, direction, size, fit), middle);
    },
    [zoomTo],
  );

  // Pinch and double tap.
  useEffect(() => {
    const element = scroller.current;
    if (!element || !active) return;
    const spread = (event: TouchEvent) => {
      const [a, b] = [event.touches[0], event.touches[1]];
      return { distance: Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY), x: (a.clientX + b.clientX) / 2, y: (a.clientY + b.clientY) / 2 };
    };
    let pinch: { distance: number; zoom: number } | null = null;
    let press: Point | null = null;
    let last: Tap | null = null;
    const start = (event: TouchEvent) => {
      if (event.touches.length === 2) {
        pinch = { distance: spread(event).distance, zoom: zoomRef.current };
        press = null;
        return;
      }
      press = event.touches.length === 1 ? { x: event.touches[0].clientX, y: event.touches[0].clientY } : null;
    };
    const move = (event: TouchEvent) => {
      if (pinch && event.touches.length === 2) {
        if (event.cancelable) event.preventDefault();
        const now = spread(event);
        zoomTo((pinch.zoom * now.distance) / Math.max(1, pinch.distance), now);
        return;
      }
      if (press && Math.hypot(event.touches[0].clientX - press.x, event.touches[0].clientY - press.y) > PRESS_SLOP) press = null;
    };
    const end = (event: TouchEvent) => {
      if (event.touches.length < 2) pinch = null;
      if (!press || event.touches.length > 0) return;
      press = null;
      const touch = event.changedTouches[0];
      const tap = { x: touch.clientX, y: touch.clientY, at: event.timeStamp };
      if (isDoubleTap(last, tap)) {
        last = null;
        toggle(tap);
      } else {
        last = tap;
      }
    };
    const cancel = () => {
      pinch = null;
      press = null;
    };
    element.addEventListener("touchstart", start, { passive: true });
    element.addEventListener("touchmove", move, { passive: false });
    element.addEventListener("touchend", end);
    element.addEventListener("touchcancel", cancel);
    return () => {
      element.removeEventListener("touchstart", start);
      element.removeEventListener("touchmove", move);
      element.removeEventListener("touchend", end);
      element.removeEventListener("touchcancel", cancel);
    };
  }, [active, zoomTo, toggle]);

  const mouse = useRef<{ touch: boolean; from: { x: number; y: number; left: number; top: number } | null; dragged: boolean }>({ touch: false, from: null, dragged: false });
  const release = () => {
    mouse.current.from = null;
  };
  const handlers = {
    // A click leaves the focus where it is, so the keys that follow draw no ring round the picture.
    // A press on the scroller itself is on its scrollbar, which keeps its own.
    onMouseDown: (event: MouseEvent<HTMLDivElement>) => {
      if (event.target !== event.currentTarget) event.preventDefault();
    },
    onPointerDown: (event: PointerEvent<HTMLDivElement>) => {
      const state = mouse.current;
      state.touch = event.pointerType === "touch";
      state.dragged = false;
      state.from = null;
      // A press on the scrollbar scrolls by itself.
      if (state.touch || event.button !== 0 || zoomRef.current === 1 || event.target === event.currentTarget) return;
      const element = event.currentTarget;
      state.from = { x: event.clientX, y: event.clientY, left: element.scrollLeft, top: element.scrollTop };
    },
    onPointerMove: (event: PointerEvent<HTMLDivElement>) => {
      const state = mouse.current;
      if (!state.from) return;
      // The button came up where the picture could not hear it.
      if (!(event.buttons & 1)) {
        state.from = null;
        return;
      }
      const dx = event.clientX - state.from.x;
      const dy = event.clientY - state.from.y;
      // A pointer capture takes the click from the picture, so only a drag captures.
      if (!state.dragged && Math.hypot(dx, dy) > PRESS_SLOP) {
        state.dragged = true;
        event.currentTarget.setPointerCapture(event.pointerId);
      }
      event.currentTarget.scrollLeft = state.from.left - dx;
      event.currentTarget.scrollTop = state.from.top - dy;
    },
    onPointerUp: release,
    onPointerCancel: release,
    onClick: (event: MouseEvent<HTMLDivElement>) => {
      const state = mouse.current;
      // A finger zooms by double tap, so its click is ignored.
      if (state.touch || state.dragged || !(event.target instanceof HTMLImageElement)) return;
      toggle({ x: event.clientX, y: event.clientY });
    },
  };

  return { scroller, zoom, zoomByKey, handlers };
}
