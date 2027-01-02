"use client";

import type { ReactNode } from "react";

import { useServerData } from "@/lib/server-connections";
import { ShellScope } from "@/lib/shell-data";

import { Splash } from "./Splash";

// Says which server the components under it mean: they read it through `useShellData` and
// `useSessionsData`. `fallback` stands until that server's connection has published.
export function ServerScope({ server, fallback = <Splash />, children }: { server: string; fallback?: ReactNode; children: ReactNode }) {
  const data = useServerData(server);
  if (!data) return fallback;
  return (
    <ShellScope shell={data.shell} sessions={data.sessions}>
      {children}
    </ShellScope>
  );
}
