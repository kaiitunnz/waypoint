"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, fetchMe, fetchServerInfo, isAuthError } from "../api";
import { needsHttps, type BackendProtocol } from "../backendAddress";
import { pageDevice, type ServerReach } from "../hostPicker";
import { serverStore, type SavedServer } from "../servers";
import type { ServerInfo } from "../types";

// A server that never answers reads as unreachable after this long.
const CHECK_TIMEOUT_MS = 6000;

// Asks a saved server whether it answers, with the device's sign-in to it; a refused one is
// reported as any call's is.
export async function checkServer(
  server: Pick<SavedServer, "url" | "token">,
  pageProtocol: BackendProtocol,
  signal?: AbortSignal,
): Promise<{ reach: ServerReach; info: ServerInfo | null }> {
  try {
    const info = await fetchServerInfo(server.url, server.token, signal);
    // A server too old for that route still says whether the sign-in holds.
    if (!info) await fetchMe(server.url, server.token);
    return { reach: "reachable", info };
  } catch (error) {
    if (error instanceof ApiError || isAuthError(error)) return { reach: "reachable", info: null };
    return { reach: needsHttps(server.url, pageProtocol) ? "needs-https" : "unreachable", info: null };
  }
}

export interface ServerChecks {
  // By the entry's key; none for a server not asked.
  reach: ReadonlyMap<string, ServerReach>;
  recheck: (server: SavedServer) => Promise<ServerReach>;
}

// Asks each signed-in server once while this is mounted, and brings its name up to date.
export function useServerChecks(servers: SavedServer[]): ServerChecks {
  const [reach, setReach] = useState<ReadonlyMap<string, ServerReach>>(new Map());
  const asked = useRef(new Set<string>());

  const recheck = useCallback(async (server: SavedServer) => {
    const say = (value: ServerReach) => setReach((current) => new Map(current).set(server.key, value));
    say("checking");
    const found = await checkServer(server, pageDevice().protocol, AbortSignal.timeout(CHECK_TIMEOUT_MS));
    if (found.info) serverStore.identify(server.token, found.info);
    say(found.reach);
    return found.reach;
  }, []);

  useEffect(() => {
    for (const server of servers) {
      const sign = `${server.key} ${server.token}`;
      if (!server.token || asked.current.has(sign)) continue;
      asked.current.add(sign);
      void recheck(server);
    }
  }, [servers, recheck]);

  return { reach, recheck };
}
