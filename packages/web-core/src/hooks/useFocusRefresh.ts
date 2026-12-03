"use client";

import { useEffect, useRef } from "react";

// Calls `onRefresh` when the window returns to view, at most once per `throttleMs`: becoming visible
// and gaining focus fire together, and one refresh serves both. Nothing is called while `enabled` is off.
export function useFocusRefresh(onRefresh: () => void, enabled = true, throttleMs = 1000): void {
  const callback = useRef(onRefresh);
  useEffect(() => {
    callback.current = onRefresh;
  });
  const last = useRef(0);

  useEffect(() => {
    if (!enabled) return;
    const onVisible = () => {
      if (document.visibilityState !== "visible") return;
      const now = Date.now();
      if (now - last.current < throttleMs) return;
      last.current = now;
      callback.current();
    };
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("focus", onVisible);
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("focus", onVisible);
    };
  }, [enabled, throttleMs]);
}
