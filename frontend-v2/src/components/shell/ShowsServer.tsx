"use client";

import { createContext, useContext, type ReactNode } from "react";

import { useAuth } from "@/lib/auth";

const ShowsServerContext = createContext<boolean | null>(null);

// A list over several servers says which one a row is of only while it shows more than one.
export function ShowsServer({ shows, children }: { shows: boolean; children: ReactNode }) {
  return <ShowsServerContext.Provider value={shows}>{children}</ShowsServerContext.Provider>;
}

// Whether what is said of the server in scope names it: as the list around says, else wherever
// the device keeps more than one server.
export function useShowsServer(): boolean {
  const said = useContext(ShowsServerContext);
  const { servers } = useAuth();
  return said ?? servers.length > 1;
}
