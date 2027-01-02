"use client";

import { useCallback, useEffect, useRef, useState, type PointerEvent, type ReactNode, type RefObject } from "react";
import { createPortal } from "react-dom";

import { useLongPress } from "@waypoint/web-core/hooks/useLongPress";
import { placeTooltip } from "@waypoint/web-core/tooltipPlacement";

import { cx } from "@/lib/cx";

import styles from "./Reveal.module.css";

const HOVER_MS = 400;
// A touch reveal outlives the release that ends the press.
const TOUCH_MS = 4000;
const MAX_WIDTH = 448;
const MARGIN = 8;

// Whether the element, or anything inside it, is wider than the room it was given. A box a pixel
// across holds text for assistive technology (`VisuallyHidden`), not for the eye; a box
// that has collapsed to nothing in width keeps its height, so it still counts.
function isCut(root: HTMLElement): boolean {
  return [root, ...root.querySelectorAll<HTMLElement>("*")].some(
    (node) => (node.clientWidth > 1 || node.clientHeight > 1) && node.scrollWidth > node.clientWidth + 1,
  );
}

interface RevealOptions {
  // The text is a machine string.
  mono?: boolean;
  // A touch long press also shows it; off where the element has its own touch reveal.
  touch?: boolean;
  // The text is cut in what it shows, not by the stylesheet, so it always has more to reveal.
  always?: boolean;
  // Above the element where there is room, with a pointer too, where what it belongs to is below.
  preferAbove?: boolean;
}

// Shows the whole of a value its element cuts: after a pause on hover with a pointer, and on a
// long press with a touch. Nothing shows for text that fits, or for a null `text`, so a masked
// value never reveals itself. Put `props` on the element whose `ref` is passed in and render `tip` beside it.
export function useReveal(ref: RefObject<HTMLElement | null>, text: string | null | undefined, { mono = false, touch = true, always = false, preferAbove = false }: RevealOptions = {}) {
  const [open, setOpen] = useState(false);
  const timer = useRef<number | null>(null);
  // A finger covers what is below the value it presses.
  const above = useRef(false);

  const clear = useCallback(() => {
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = null;
  }, []);
  const hide = useCallback(() => {
    clear();
    setOpen(false);
  }, [clear]);
  const cut = () => Boolean(text && ref.current && (always || isCut(ref.current)));
  const show = (touching: boolean) => {
    if (!cut()) return;
    above.current = touching || preferAbove;
    setOpen(true);
  };
  useEffect(() => clear, [clear]);
  // Any press, a scroll or a resize ends it.
  useEffect(() => {
    if (!open) return;
    const viewport = window.visualViewport;
    document.addEventListener("pointerdown", hide, true);
    window.addEventListener("scroll", hide, true);
    window.addEventListener("resize", hide);
    viewport?.addEventListener("resize", hide);
    return () => {
      document.removeEventListener("pointerdown", hide, true);
      window.removeEventListener("scroll", hide, true);
      window.removeEventListener("resize", hide);
      viewport?.removeEventListener("resize", hide);
    };
  }, [open, hide]);

  // Placed as it mounts, before it paints: below the value, or above where there is no room
  // below, kept inside the visible window and wrapped to its width.
  const place = useCallback(
    (tip: HTMLDivElement | null) => {
      const element = ref.current;
      if (!tip || !element) return;
      const viewport = window.visualViewport;
      const left = viewport?.offsetLeft ?? 0;
      const top = viewport?.offsetTop ?? 0;
      const region = { left, top, right: left + (viewport?.width ?? window.innerWidth), bottom: top + (viewport?.height ?? window.innerHeight) };
      Object.assign(tip.style, { left: "0px", top: "0px", maxHeight: "", maxWidth: `${Math.min(MAX_WIDTH, region.right - region.left - 2 * MARGIN)}px` });
      // The measured size is fractional, and `placeTooltip` leaves it the room it was measured in, so
      // the width is not set: a rounded one would wrap the last word.
      const size = tip.getBoundingClientRect();
      const placed = placeTooltip(element.getBoundingClientRect(), { width: size.width, height: size.height }, region, {
        margin: MARGIN,
        gap: 6,
        prefer: above.current ? "above" : "below",
      });
      Object.assign(tip.style, { left: `${placed.left}px`, top: `${placed.top}px`, maxHeight: `${placed.maxHeight}px`, visibility: "visible" });
    },
    [ref],
  );

  const press = useLongPress(() => {
    show(true);
    timer.current = window.setTimeout(hide, TOUCH_MS);
  });
  const props = {
    ...(touch ? press : {}),
    onPointerEnter: (event: PointerEvent) => {
      if (event.pointerType === "touch") return;
      clear();
      timer.current = window.setTimeout(() => show(false), HOVER_MS);
    },
    // A touch that lifts ends its press, not the reveal it opened. A mouse press acts on the
    // element, so it ends a pause still running.
    onPointerLeave: (event: PointerEvent) => {
      if (event.pointerType !== "touch") hide();
    },
    // A long press that shows nothing would only swallow a slow tap, so one arms on a cut value.
    onPointerDown: (event: PointerEvent) => {
      if (event.pointerType !== "touch") hide();
      else if (touch && cut()) press.onPointerDown(event);
    },
  };
  const tip =
    open && text
      ? createPortal(
          <div ref={place} role="tooltip" className={cx(styles.tip, mono && styles.mono)}>
            {text}
          </div>,
          document.body,
        )
      : null;
  return { props, tip };
}

interface CutProps {
  // What a reveal shows; null shows none.
  text: string | null | undefined;
  mono?: boolean;
  always?: boolean;
  title?: string;
  className?: string;
  children?: ReactNode;
}

// A span of text that is cut to one line with an ellipsis, with the reveal. `className` places
// the span (its width and colour); the cut is drawn by the box inside it, or by the `children`
// where they draw their own, as `FileName` does.
export function Cut({ text, mono, always, title, className, children }: CutProps) {
  const ref = useRef<HTMLSpanElement>(null);
  const reveal = useReveal(ref, text, { mono, always });
  return (
    <>
      <span ref={ref} className={cx(className, styles.cut)} title={title} {...reveal.props}>
        <span className={styles.text}>{children ?? text}</span>
      </span>
      {reveal.tip}
    </>
  );
}
