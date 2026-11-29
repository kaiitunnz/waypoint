"use client";

import { useCallback, useEffect, useRef, useState, type PointerEvent, type ReactNode, type RefObject } from "react";
import { createPortal } from "react-dom";

import { useLongPress } from "@waypoint/web-core/hooks/useLongPress";
import { usePopoverAnchor } from "@waypoint/web-core/hooks/use-popover-anchor";

import { cx } from "@/lib/cx";

import styles from "./Reveal.module.css";

const HOVER_MS = 400;
// A touch reveal has no pointer leaving to end it.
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
// value never reveals itself. Put the element's `ref` and `props` on it and render `tip` beside it.
export function useReveal(ref: RefObject<HTMLElement | null>, text: string | null | undefined, { mono = false, touch = true, always = false }: RevealOptions = {}) {
  const [open, setOpen] = useState(false);
  const timer = useRef<number | null>(null);
  const anchor = usePopoverAnchor(ref, open, "left", { gap: 6 });

  const clear = useCallback(() => {
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = null;
  }, []);
  const hide = useCallback(() => {
    clear();
    setOpen(false);
  }, [clear]);
  const show = () => {
    if (text && ref.current && (always || isCut(ref.current))) setOpen(true);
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
    onPointerLeave: hide,
  };
  const tip =
    open && text && anchor.style
      ? createPortal(
          <div role="tooltip" className={cx(styles.tip, mono && styles.mono)} style={{ ...anchor.style, maxWidth: Math.min(MAX_WIDTH, anchor.bounds?.maxWidth ?? MAX_WIDTH) }}>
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
      <span ref={ref} className={className} title={title} {...reveal.props}>
        {children ?? text}
      </span>
      {reveal.tip}
    </>
  );
}
