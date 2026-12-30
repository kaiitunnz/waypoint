"use client";

import {
  CSSProperties,
  RefObject,
  useCallback,
  useLayoutEffect,
  useState,
} from "react";

import { popoverAlign, type PopoverAlign } from "../popoverAlign";

// Where the popover is pinned relative to its anchor, usually its trigger. ``dropdown``
// drops the panel just below the anchor and is portaled to ``document.body`` with
// ``position: fixed``, so an ``overflow: hidden`` ancestor of the anchor can't
// clip it; ``rise`` is the same portaled panel above the anchor. ``composer``
// renders the panel in-tree above the anchor; CSS owns its
// ``position: absolute`` bottom/right anchor, so the hook emits no position,
// only bounds.
export type PopoverPlacement = "dropdown" | "rise" | "composer";

interface PopoverAnchorOptions {
  gap?: number;
  // Below this viewport width, return null style/bounds so the caller's CSS
  // bottom-sheet media query takes over instead of the fixed drop-down. Omit
  // for popovers whose mobile styling is specific to a different anchor and
  // must not apply once portaled.
  deferBelow?: number;
  // Minimum inset kept between the panel and every visual-viewport edge.
  margin?: number;
  // The panel's width, which an `auto` alignment compares with the anchor's.
  panelWidth?: number;
}

// The space available for the panel to grow into, measured from its fixed
// anchor toward the free edges, in layout-viewport CSS pixels. Callers clamp a
// saved size against these bounds on every remeasurement.
export interface PopoverBounds {
  minWidth: number;
  maxWidth: number;
  minHeight: number;
  maxHeight: number;
}

export interface PopoverAnchor {
  // Fixed-position style for the ``dropdown`` and ``rise`` placements; null for ``composer``
  // (CSS owns its anchor) and whenever the popover is closed or deferred to a
  // mobile media query.
  style: CSSProperties | null;
  // Placement-aware growth bounds; null when closed or deferred.
  bounds: PopoverBounds | null;
  // The anchor edge the panel is pinned to.
  align: PopoverAlign;
}

const CLOSED: PopoverAnchor = { style: null, bounds: null, align: "left" };

// Usable minimums the panel may shrink to before the available viewport is the
// tighter constraint; kept in sync with the RFC's proposed initial bounds.
const MIN_WIDTH = 320;
const MIN_HEIGHT = 240;

// Fixed-viewport coordinates and growth bounds for a popover anchored to an
// element. The dropdown and rise placements position the panel ``fixed`` just
// below or above the anchor and pin it to the anchor's left or right edge;
// the composer placement leaves positioning to CSS and only reports bounds. All
// compute available space from the visual viewport so the panel never runs past
// a screen edge, and re-measure while open so the panel tracks scroll, resize,
// and visual-viewport pan/zoom.
export function usePopoverAnchor(
  anchorRef: RefObject<HTMLElement | null>,
  open: boolean,
  align: PopoverAlign | "auto",
  { gap = 10, deferBelow, margin = 8, panelWidth = 0 }: PopoverAnchorOptions = {},
  placement: PopoverPlacement = "dropdown",
): PopoverAnchor {
  const [anchor, setAnchor] = useState<PopoverAnchor>(CLOSED);

  const measure = useCallback(() => {
    const el = anchorRef.current;
    if (!el) return;
    if (deferBelow !== undefined && window.innerWidth <= deferBelow) {
      setAnchor(CLOSED);
      return;
    }

    const vv = window.visualViewport;
    const visualLeft = vv?.offsetLeft ?? 0;
    const visualTop = vv?.offsetTop ?? 0;
    const visualWidth = vv?.width ?? window.innerWidth;
    const visualHeight = vv?.height ?? window.innerHeight;
    const visualRight = visualLeft + visualWidth;
    const visualBottom = visualTop + visualHeight;

    const rect = el.getBoundingClientRect();
    const anchorLeft = visualLeft + rect.left;
    const anchorTop = visualTop + rect.top;
    const anchorRight = visualLeft + rect.right;
    const anchorBottom = visualTop + rect.bottom;

    const pinned =
      align === "auto"
        ? popoverAlign({ left: anchorLeft, width: rect.width }, panelWidth, visualRight - margin)
        : align;

    let availableWidth: number;
    let availableHeight: number;
    let style: CSSProperties | null;

    if (placement === "composer") {
      // Anchor bottom/right; grow toward the top/left viewport margins. The
      // panel's right edge tracks the anchor's right edge, its bottom edge
      // sits ``gap`` above the anchor's top edge.
      availableWidth = anchorRight - visualLeft - margin;
      availableHeight = anchorTop - gap - visualTop - margin;
      style = null;
    } else {
      // Pin to the anchor's edge below or above it and grow away from it.
      const common: CSSProperties =
        placement === "rise"
          ? { position: "fixed", bottom: window.innerHeight - rect.top + gap, top: "auto" }
          : { position: "fixed", top: rect.bottom + gap, bottom: "auto" };
      style =
        pinned === "right"
          ? {
              ...common,
              right: Math.max(margin, window.innerWidth - rect.right),
              left: "auto",
            }
          : { ...common, left: Math.max(margin, rect.left), right: "auto" };
      availableWidth =
        pinned === "right"
          ? anchorRight - visualLeft - margin
          : visualRight - anchorLeft - margin;
      availableHeight =
        placement === "rise"
          ? anchorTop - gap - visualTop - margin
          : visualBottom - (anchorBottom + gap) - margin;
    }

    const maxWidth = Math.max(0, Math.round(availableWidth));
    const maxHeight = Math.max(0, Math.round(availableHeight));
    setAnchor({
      style,
      align: pinned,
      bounds: {
        maxWidth,
        maxHeight,
        minWidth: Math.min(MIN_WIDTH, maxWidth),
        minHeight: Math.min(MIN_HEIGHT, maxHeight),
      },
    });
  }, [anchorRef, align, gap, deferBelow, margin, panelWidth, placement]);

  useLayoutEffect(() => {
    if (!open) {
      setAnchor(CLOSED);
      return;
    }
    measure();
    window.addEventListener("scroll", measure, true);
    window.addEventListener("resize", measure);
    const vv = window.visualViewport;
    vv?.addEventListener("resize", measure);
    vv?.addEventListener("scroll", measure);
    // A centred dialog moves its contents as its own height changes.
    const anchored = anchorRef.current;
    const dialog = anchored?.closest('[role="dialog"]');
    const resized = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    if (anchored) resized?.observe(anchored);
    if (dialog) resized?.observe(dialog);
    return () => {
      resized?.disconnect();
      window.removeEventListener("scroll", measure, true);
      window.removeEventListener("resize", measure);
      vv?.removeEventListener("resize", measure);
      vv?.removeEventListener("scroll", measure);
    };
  }, [open, measure, anchorRef]);

  return anchor;
}
