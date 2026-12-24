"use client";

import { useCallback, useEffect, useRef, useState, type RefObject } from "react";

// Far enough up that anything scrolled past still counts as in view.
const ABOVE = "100000px 0px 0px 0px";

function scroller(node: Element): Element | null {
  for (let element = node.parentElement; element && element !== document.body; element = element.parentElement) {
    if (/auto|scroll/.test(getComputedStyle(element).overflowY)) return element;
  }
  return null;
}

export interface PinnedHeading {
  // For a mark just before the heading, and one just after it.
  topRef: RefObject<HTMLDivElement | null>;
  footRef: (node: HTMLDivElement | null) => void;
  // Whether what the heading heads is below the view, which holds the heading at its foot.
  pinned: boolean;
  // Scrolls to what is below, while pinned.
  bringUp: () => void;
}

// A heading styled to stick to the foot of its list while its own place is below the view.
export function usePinnedHeading(): PinnedHeading {
  const topRef = useRef<HTMLDivElement>(null);
  const [foot, setFoot] = useState<HTMLDivElement | null>(null);
  const [pinned, setPinned] = useState(false);
  useEffect(() => {
    if (!foot || typeof IntersectionObserver === "undefined") {
      setPinned(false);
      return;
    }
    const observer = new IntersectionObserver((entries) => setPinned(!entries[entries.length - 1].isIntersecting), {
      root: scroller(foot),
      rootMargin: ABOVE,
    });
    observer.observe(foot);
    return () => observer.disconnect();
  }, [foot]);
  const bringUp = useCallback(() => {
    if (pinned) topRef.current?.scrollIntoView({ block: "start" });
  }, [pinned]);
  return { topRef, footRef: setFoot, pinned, bringUp };
}
