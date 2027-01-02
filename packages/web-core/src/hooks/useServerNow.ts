"use client";

import { createContext, useContext, useEffect, useState, useSyncExternalStore } from "react";

import { serverClockOffset, subscribeServerClock } from "../serverClock";

// The address of the server whose clock everything under reads; null for the server on screen.
export const ServerClockContext = createContext<string | null>(null);

// This client's clock, ticking, for a list of several servers' items, each read at its own server's
// offset.
export function useClientNow(intervalMs = 60_000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(timer);
  }, [intervalMs]);
  return now;
}

export function useServerNow(intervalMs = 60_000): number {
  const host = useContext(ServerClockContext);
  const offset = useSyncExternalStore(subscribeServerClock, () => serverClockOffset(host), () => 0);
  return useClientNow(intervalMs) + offset;
}
