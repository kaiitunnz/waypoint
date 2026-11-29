"use client";

import { useCallback, useEffect, useRef, useState, type PointerEvent, type ReactNode, type RefObject } from "react";
import { createPortal } from "react-dom";

import { useLongPress } from "@waypoint/web-core/hooks/useLongPress";
import { usePopoverAnchor } from "@waypoint/web-core/hooks/use-popover-anchor";

import { cx } from "@/lib/cx";

import styles from "./Reveal.module.css";

const HOVER_MS = 400;
// A touch reveal outlives the release that ends the press.
const TOUCH_MS = 4000;
const MAX_WIDTH = 448;

// Whether the element, or anything inside it, is wider than the room it was given.
function isCut(root: HTMLElement): boolean {
  return [root, ...root.querySelectorAll<HTMLElement>("*")].some((node) => node.scrollWidth > node.clientWidth + 1);
}

interface RevealOptions {
  // The text is a machine string.
  mono?: boolean;
  // A touch long press also shows it; off where the element has its own touch reveal.
  touch?: boolean;
  // The text is cut in what it shows, not by the stylesheet, so it always has more to reveal.
  always?: boolean;
}

// Shows the whole of a value its element cuts: after a pause on hover with a pointer, and on a
// long press with a touch. Nothing shows for text that fits, or for a null `text`, so a masked
// value never reveals itself. Put `props` on the element whose `ref` is passed in and render `tip` beside it.
export function useReveal(ref: RefObject<HTMLElement | null>, text: string | null | undefined, { mono = false, touch = true, always = false }: RevealOptions = {}) {
  const [open, setOpen] = useState(false);
  // The side with room: it grows left from a value in the right half of the window and rises
  // from one near the bottom.
  const [place, setPlace] = useState<{ align: "left" | "right"; rise: boolean }>({ align: "left", rise: false });
  const timer = useRef<number | null>(null);
  const anchor = usePopoverAnchor(ref, open, place.align, { gap: 6 }, place.rise ? "rise" : "dropdown");

  const clear = useCallback(() => {
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = null;
  }, []);
  const hide = useCallback(() => {
    clear();
    setOpen(false);
  }, [clear]);
  const cut = () => Boolean(text && ref.current && (always || isCut(ref.current)));
  const show = () => {
    const element = ref.current;
    if (!element || !cut()) return;
    const rect = element.getBoundingClientRect();
    setPlace({ align: rect.left + rect.width / 2 > window.innerWidth / 2 ? "right" : "left", rise: rect.bottom > (window.visualViewport?.height ?? window.innerHeight) * 0.7 });
    setOpen(true);
  };
  useEffect(() => clear, [clear]);
  // Any press, or a scroll, ends it.
  useEffect(() => {
    if (!open) return;
    document.addEventListener("pointerdown", hide, true);
    window.addEventListener("scroll", hide, true);
    return () => {
      document.removeEventListener("pointerdown", hide, true);
      window.removeEventListener("scroll", hide, true);
    };
  }, [open, hide]);

  const press = useLongPress(() => {
    show();
    timer.current = window.setTimeout(hide, TOUCH_MS);
  });
  const props = {
    ...(touch ? press : {}),
    onPointerEnter: (event: PointerEvent) => {
      if (event.pointerType === "touch") return;
      clear();
      timer.current = window.setTimeout(show, HOVER_MS);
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
    open && text && anchor.style
      ? createPortal(
          <div role="tooltip" className={cx(styles.tip, mono && styles.mono)} style={{ ...anchor.style, maxWidth: Math.min(MAX_WIDTH, anchor.bounds?.maxWidth ?? MAX_WIDTH), maxHeight: anchor.bounds?.maxHeight }}>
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

// A span of text its stylesheet cuts, with the reveal.
export function Cut({ text, mono, always, title, className, children }: CutProps) {
  const ref = useRef<HTMLSpanElement>(null);
  const reveal = useReveal(ref, text, { mono, always });
  return (
    <>
      <span ref={ref} className={cx(className, styles.cut)} title={title} {...reveal.props}>
        {children ?? text}
      </span>
      {reveal.tip}
    </>
  );
}
