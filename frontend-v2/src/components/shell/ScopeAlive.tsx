"use client";

import { useCallback, type ReactNode } from "react";

import { ScopeAliveContext } from "@/lib/server-router";
import { useMountedRef } from "@/lib/useMountedRef";

// A late answer opens a page only while what asked for it is still on screen.
export function ScopeAlive({ children }: { children: ReactNode }) {
  const mountedRef = useMountedRef();
  const alive = useCallback(() => mountedRef.current, [mountedRef]);
  return <ScopeAliveContext.Provider value={alive}>{children}</ScopeAliveContext.Provider>;
}
