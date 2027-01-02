"use client";

import { useMemo } from "react";

import type { SavedServer } from "@waypoint/web-core/servers";

import { useAuth } from "@/lib/auth";
import { useShellData } from "@/lib/shell-data";

export interface LinkSurroundings {
  // The server whose links these are: its address, sign-in and entry on this device.
  host: string;
  token: string;
  self: SavedServer;
  // Every other server the app keeps, signed in or not.
  others: SavedServer[];
}

export function useLinkSurroundings(): LinkSurroundings {
  const { host, token, saved } = useShellData();
  const { servers } = useAuth();
  const others = useMemo(() => servers.filter((server) => server.key !== saved.key), [servers, saved.key]);
  return { host, token, self: saved, others };
}
