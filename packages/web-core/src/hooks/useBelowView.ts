"use client";

import { useEffect, useState } from "react";

// Far enough up that anything scrolled past still counts as in view.
const ABOVE = "100000px 0px 0px 0px";

function scroller(node: Element): Element | null {
  for (let element = node.parentElement; element && element !== document.body; element = element.parentElement) {
    if (/auto|scroll/.test(getComputedStyle(element).overflowY)) return element;
  }
  return null;
}

// Whether the element given the returned ref lies below the bottom of what scrolls it, or of the
// window.
export function useBelowView<T extends Element>(): [(node: T | null) => void, boolean] {
  const [node, setNode] = useState<T | null>(null);
  const [below, setBelow] = useState(false);
  useEffect(() => {
    if (!node || typeof IntersectionObserver === "undefined") {
      setBelow(false);
      return;
    }
    const observer = new IntersectionObserver((entries) => setBelow(!entries[entries.length - 1].isIntersecting), {
      root: scroller(node),
      rootMargin: ABOVE,
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, [node]);
  return [setNode, below];
}
