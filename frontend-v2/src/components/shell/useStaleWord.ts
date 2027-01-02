"use client";

import { staleWord } from "@waypoint/web-core/merged";

import { useAuth } from "@/lib/auth";
import { useShellData } from "@/lib/shell-data";

// What a row of the server in scope says in place of its state, where that server is not heard
// from. With one server kept, rows read as the server left them.
export function useStaleWord(): string | null {
  const { standing } = useShellData();
  const { servers } = useAuth();
  return servers.length > 1 ? staleWord(standing) : null;
}
