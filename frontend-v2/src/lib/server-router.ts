"use client";

import { useRouter } from "next/navigation";
import { createContext, useContext, useMemo } from "react";

// Whether the server's tree a component belongs to is still the one on screen.
export const ScopeAliveContext = createContext<() => boolean>(() => true);

// Next's router for navigation that belongs to a server. A request the server left answers late
// (a session launched, a fork made) must not open its page over the server now on screen.
export function useServerRouter(): ReturnType<typeof useRouter> {
  const router = useRouter();
  const alive = useContext(ScopeAliveContext);
  return useMemo(
    () => ({
      ...router,
      push: (...args: Parameters<typeof router.push>) => {
        if (alive()) router.push(...args);
      },
      replace: (...args: Parameters<typeof router.replace>) => {
        if (alive()) router.replace(...args);
      },
      back: () => {
        if (alive()) router.back();
      },
      forward: () => {
        if (alive()) router.forward();
      },
    }),
    [router, alive],
  );
}
