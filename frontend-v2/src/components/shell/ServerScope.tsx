"use client";

import { usePathname, useRouter } from "next/navigation";
import { Fragment, useCallback, useEffect, useLayoutEffect, useState, type ReactNode } from "react";

import { selectServerClock } from "@waypoint/web-core/serverClock";
import { hrefAfterSwitch } from "@waypoint/web-core/shellNav";

import { useAuth } from "@/lib/auth";
import { ScopeAliveContext } from "@/lib/server-router";
import { useMountedRef } from "@/lib/useMountedRef";

import { Splash } from "./AuthGate";

// Everything under here belongs to one server: a switch mounts it all afresh, so no list, count,
// clock, dialog or toast of a server left behind stays. State kept outside React is keyed by the
// server's address.
export function ServerScope({ children }: { children: ReactNode }) {
  const { host, current } = useAuth();
  const pathname = usePathname();
  const router = useRouter();
  const key = current?.key ?? null;
  // The server shown last, whose pages the path may still name.
  const [shown, setShown] = useState<string | null>(null);
  // Switched from a page of one server's: the new one is shown once the path has left it.
  const away = hrefAfterSwitch(pathname);
  const leaving = key !== null && shown !== null && key !== shown && away !== pathname;
  if (key !== null && key !== shown && !leaving) setShown(key);

  useEffect(() => {
    if (leaving) router.replace(away);
  }, [leaving, away, router]);

  useLayoutEffect(() => {
    selectServerClock(host || null);
  }, [host]);

  if (leaving) return <Splash />;
  return (
    <Fragment key={`${key ?? ""} ${host}`}>
      <Alive>{children}</Alive>
    </Fragment>
  );
}

function Alive({ children }: { children: ReactNode }) {
  const mountedRef = useMountedRef();
  const alive = useCallback(() => mountedRef.current, [mountedRef]);
  return <ScopeAliveContext.Provider value={alive}>{children}</ScopeAliveContext.Provider>;
}
