"use client";

import { useCallback, useLayoutEffect, useRef } from "react";

// A callback that stays the same and runs the latest `run`, for one held past its render, as a
// notice's Retry is.
export function useLatestCallback<Args extends unknown[], Result>(run: (...args: Args) => Result): (...args: Args) => Result {
  const latest = useRef(run);
  useLayoutEffect(() => {
    latest.current = run;
  });
  return useCallback((...args: Args) => latest.current(...args), []);
}
