"use client";

import { useCallback, useState, type RefCallback } from "react";

// A ref callback for an element and what `check` says of its width, kept as it resizes. The check runs
// where the width is measured, so the component draws again when its answer changes and not with each
// frame of a resize. The element is measured before the first paint; `initial` stands in until then.
// `check` stays the same function while its inputs do: a new one measures again.
export function useElementWidth<T extends HTMLElement, R extends string | number | boolean>(check: (width: number) => R, initial: R): [RefCallback<T>, R] {
  const [answer, setAnswer] = useState(initial);
  const ref = useCallback(
    (node: T | null) => {
      if (!node) return;
      const measure = () => setAnswer(check(node.clientWidth));
      measure();
      if (typeof ResizeObserver === "undefined") return;
      const observer = new ResizeObserver(measure);
      observer.observe(node);
      return () => observer.disconnect();
    },
    [check],
  );
  return [ref, answer];
}
