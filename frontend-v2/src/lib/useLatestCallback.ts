"use client";

import { useCallback, useEffect, useRef } from "react";

// A callback that stays the same and runs the latest `run`, for one held past its render, as a
// notice's Retry is.
export function useLatestCallback(run: () => void): () => void {
  const latest = useRef(run);
  useEffect(() => {
    latest.current = run;
  });
  return useCallback(() => latest.current(), []);
}
