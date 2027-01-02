"use client";

import { usePathname, useRouter } from "next/navigation";
import { Fragment, useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";

import { selectServerClock } from "@waypoint/web-core/serverClock";
import { hrefAfterSwitch } from "@waypoint/web-core/shellNav";

import { useAuth } from "@/lib/auth";
import { ScopeAliveContext } from "@/lib/server-router";

import styles from "./AuthGate.module.css";

// Everything under here belongs to one server: a switch mounts it all afresh, so no list, count,
// clock, dialog or toast of the server left stays. State kept outside React is keyed by the
// server's address.
export function ServerScope({ children }: { children: ReactNode }) {
  const { host, current } = useAuth();
  const pathname = usePathname();
  const router = useRouter();
  const key = current?.key ?? null;
  // The server shown last, whose pages the path may still name.
  const [shown, setShown] = useState<string | null>(null);
  // Switched from a page of one server's: the new one is shown once the path has left it.
  const leaving = key !== null && shown !== null && key !== shown && hrefAfterSwitch(pathname) !== pathname;
  if (key !== null && key !== shown && !leaving) setShown(key);

  useEffect(() => {
    if (leaving) router.replace(hrefAfterSwitch(pathname));
  }, [leaving, pathname, router]);

  useLayoutEffect(() => {
    selectServerClock(host || null);
  }, [host]);

  if (leaving) return <div className={styles.splash} />;
  return (
    <Fragment key={`${key ?? ""} ${host}`}>
      <Alive>{children}</Alive>
    </Fragment>
  );
}

function Alive({ children }: { children: ReactNode }) {
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const alive = useCallback(() => mounted.current, []);
  return <ScopeAliveContext.Provider value={alive}>{children}</ScopeAliveContext.Provider>;
}
