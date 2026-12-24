"use client";

import { useEffect, useRef, type RefObject } from "react";

// Scrolls the selected option into view on keyboard moves only, so an arriving answer leaves the
// scroll position alone.
export function useScrollToMoved<T extends HTMLElement>(moveSeq: number): RefObject<T | null> {
  const container = useRef<T>(null);
  const seen = useRef(moveSeq);
  useEffect(() => {
    if (seen.current === moveSeq) return;
    seen.current = moveSeq;
    container.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" });
  }, [moveSeq]);
  return container;
}
