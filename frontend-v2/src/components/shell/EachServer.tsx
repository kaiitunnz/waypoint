"use client";

import type { ReactNode } from "react";

import type { ListedServer } from "@/lib/listed-servers";

import { ServerScope } from "./ServerScope";

// `children` once for each server read, in that server's scope: for a hook that reads one server.
export function EachServer({ servers, children }: { servers: readonly ListedServer[]; children: (server: ListedServer) => ReactNode }) {
  return servers.map((server) => (
    // A server that moved, or whose connection started over, is read afresh.
    <ServerScope key={`${server.saved.key} ${server.tag.host} ${server.data?.generation ?? 0}`} server={server.saved.key} fallback={null}>
      {children(server)}
    </ServerScope>
  ));
}
