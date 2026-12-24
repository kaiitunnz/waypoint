"use client";

import { useEffect, useRef, type RefObject } from "react";

// Scrolls the selected option into view after the keyboard moves the highlight, and only then: an
// answer arriving leaves the list where the reader has it.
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
