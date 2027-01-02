"use client";

import { useEffect, useState } from "react";

import { AWAY_AFTER_MS, serverStanding, type ServerStanding } from "../merged";
import type { ConnectionState } from "../session/connection";

// Where a signed-in server stands, by its socket: one closed for a while leaves its lists old.
export function useServerStanding(connection: ConnectionState, reached: boolean, url: string): ServerStanding {
  const open = connection === "open";
  const [downLong, setDownLong] = useState(false);
  useEffect(() => {
    if (open) return;
    const timer = setTimeout(() => setDownLong(true), AWAY_AFTER_MS);
    return () => {
      clearTimeout(timer);
      setDownLong(false);
    };
  }, [open]);
  return serverStanding({
    signedIn: true,
    open,
    reached,
    downMs: downLong ? AWAY_AFTER_MS : 0,
    url,
    pageProtocol: window.location.protocol === "https:" ? "https" : "http",
  });
}
