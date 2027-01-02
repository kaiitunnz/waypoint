"use client";

import { useState } from "react";

import { readRecentHosts, type RecentHost } from "../recentHosts";
import type { SavedServer } from "../servers";

// The recent hosts, read again whenever the saved servers change, which is when they do.
export function useRecentHosts(servers: SavedServer[]): RecentHost[] {
  const [read, setRead] = useState(() => ({ servers, recents: readRecentHosts() }));
  if (read.servers !== servers) setRead({ servers, recents: readRecentHosts() });
  return read.recents;
}
