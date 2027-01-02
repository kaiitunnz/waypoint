"use client";

import { useMemo } from "react";

import { detachedContext } from "@/components/session/SessionContext";
import { useShellData } from "@/lib/shell-data";

// What a detail renders transcript content in: no session view to open files in.
export function useDetailContext(sessionId: string, cwd: string, agentName: string) {
  const { host, token, serverRef } = useShellData();
  return useMemo(() => detachedContext(host, token, serverRef, sessionId, cwd, agentName), [host, token, serverRef, sessionId, cwd, agentName]);
}
