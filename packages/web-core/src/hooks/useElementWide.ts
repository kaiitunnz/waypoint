"use client";

import { useCallback, useRef, useState, type RefCallback } from "react";

// A ref callback for an element and whether it is at least `minWidth` wide, kept as it resizes.
export function useElementWide<T extends HTMLElement>(minWidth: number): [RefCallback<T>, boolean] {
  const [wide, setWide] = useState(false);
  const observer = useRef<ResizeObserver | null>(null);
  const ref = useCallback(
    (node: T | null) => {
      observer.current?.disconnect();
      observer.current = null;
      if (!node || typeof ResizeObserver === "undefined") return;
      const next = new ResizeObserver((entries) => {
        for (const entry of entries) setWide(entry.contentRect.width >= minWidth);
      });
      next.observe(node);
      observer.current = next;
    },
    [minWidth],
  );
  return [ref, wide];
}
