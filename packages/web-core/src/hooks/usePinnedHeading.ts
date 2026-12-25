"use client";

import { useEffect, useRef, useState, type RefObject } from "react";

// Far enough up that anything scrolled past still counts as in view.
const ABOVE = "100000px 0px 0px 0px";

function scroller(node: Element): Element | null {
  for (let element = node.parentElement; element && element !== document.body; element = element.parentElement) {
    if (/auto|scroll/.test(getComputedStyle(element).overflowY)) return element;
  }
  return null;
}

export interface PinnedHeading {
  // A mark just before the heading, where a click on it scrolls.
  topRef: RefObject<HTMLDivElement | null>;
  // A mark just after the heading, watched to tell whether it is pinned.
  footRef: (node: HTMLDivElement | null) => void;
  // Whether what the heading heads is below the view.
  pinned: boolean;
  // For the heading button.
  buttonProps: {
    tabIndex: number;
    "aria-disabled": boolean;
    onMouseDown: (event: { preventDefault: () => void }) => void;
    onClick: () => void;
  };
}

// A heading that sticks to the foot of its list while its own place is below the view.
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
  const buttonProps = {
    tabIndex: pinned ? 0 : -1,
    "aria-disabled": !pinned,
    // The search field keeps the focus, and a phone its keyboard.
    onMouseDown: (event: { preventDefault: () => void }) => event.preventDefault(),
    onClick: () => {
      if (pinned) topRef.current?.scrollIntoView({ block: "start" });
    },
  };
  return { topRef, footRef: setFoot, pinned, buttonProps };
}
