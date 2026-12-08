"use client";

import { useEffect, useState } from "react";

import type { SessionStream } from "./useSessionStream";

// A transcript being read away from its end is trimmed only once its tab has been hidden this long.
const AWAY_MS = 10 * 60_000;

function useHiddenFor(ms: number): boolean {
  const [hidden, setHidden] = useState(false);
  useEffect(() => {
    let timer: number | undefined;
    const update = () => {
      window.clearTimeout(timer);
      if (document.visibilityState === "hidden") timer = window.setTimeout(() => setHidden(true), ms);
      else setHidden(false);
    };
    update();
    document.addEventListener("visibilitychange", update);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", update);
    };
  }, [ms]);
  return hidden;
}

// Trims the stream's transcript past `limit` events whenever it may; null leaves it whole.
export function useTranscriptTrim({ events, following, historyHeld, loadingOlder, trim }: SessionStream, limit: number | null) {
  const away = useHiddenFor(AWAY_MS);
  useEffect(() => {
    trim(limit, away);
  }, [trim, limit, away, events, following, historyHeld, loadingOlder]);
}
