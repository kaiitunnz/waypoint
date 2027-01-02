"use client";

// The servers this device keeps, each with what was read of it, for the lists that cover several,
// and what gathers a hook's answers from each of them.

import { useCallback, useLayoutEffect, useMemo, useState, useSyncExternalStore } from "react";

import {
  askSessionKeys,
  mergeAsks,
  sessionRow,
  standingStale,
  type ServerStanding,
  type ServerTag,
} from "@waypoint/web-core/merged";
import { serverClockOffset, subscribeServerClock } from "@waypoint/web-core/serverClock";
import { serverRef, type SavedServer } from "@waypoint/web-core/servers";

import { useAuth } from "@/lib/auth";
import { useAllServerData, useServerTargets, type ServerData } from "@/lib/server-connections";
import { useShellData } from "@/lib/shell-data";

export interface ListedServer {
  tag: ServerTag;
  saved: SavedServer;
  standing: ServerStanding;
  // Not heard from, where more than one server is kept: with one, its lists read as it left them.
  stale: boolean;
  // Undefined until read: while connecting, or signed out of since before the page loaded.
  data: ServerData | undefined;
}

// Every server kept, in the order added.
export function useSavedServers(): ListedServer[] {
  const targets = useServerTargets();
  const all = useAllServerData();
  const offsets = useSyncExternalStore(
    subscribeServerClock,
    () => targets.map((target) => serverClockOffset(target.host)).join(" "),
    () => "",
  );
  return useMemo(() => {
    const clocks = offsets.split(" ").map(Number);
    return targets.map(({ server, host, token }, index) => {
      const data = all.get(server.key);
      const standing: ServerStanding = !token ? "signed-out" : (data?.shell.standing ?? "loading");
      const tag = { key: server.key, ref: serverRef(server), name: server.name, host, offset: clocks[index] || 0 };
      return { tag, saved: server, standing, stale: targets.length > 1 && standingStale(standing), data };
    });
  }, [targets, all, offsets]);
}

// The ones the tab's lists show.
export function useListedServers(): ListedServer[] {
  const saved = useSavedServers();
  const { hidden } = useAuth();
  return useMemo(() => saved.filter((server) => !hidden.includes(server.saved.key)), [saved, hidden]);
}

// The sessions the servers given list and the asks that wait on them, each as one list.
export function useListedRows(servers: readonly ListedServer[]) {
  const rows = useMemo(
    () => servers.flatMap(({ tag, data }) => (data?.sessions.visible ?? []).map((session) => sessionRow(tag, session))),
    [servers],
  );
  const asks = useMemo(
    () => mergeAsks(servers.map(({ tag, data }) => ({ server: tag, asks: data?.sessions.pendingAsks?.items ?? [] }))),
    [servers],
  );
  const askKeys = useMemo(() => askSessionKeys(asks), [asks]);
  return { rows, asks, askKeys };
}

export type Publish<T> = (server: string, value: T | null) => void;

// What a hook read of each server, by server key: a component per server, each calling the hook in
// that server's scope, hands it up with `usePublished`.
export function useServerReads<T>(): [ReadonlyMap<string, T>, Publish<T>] {
  const [reads, setReads] = useState<ReadonlyMap<string, T>>(new Map());
  const publish = useCallback<Publish<T>>((server, value) => {
    setReads((current) => {
      if (value === null ? !current.has(server) : current.get(server) === value) return current;
      const next = new Map(current);
      if (value === null) next.delete(server);
      else next.set(server, value);
      return next;
    });
  }, []);
  return [reads, publish];
}

// `value` must keep its identity while it says the same.
export function usePublished<T>(publish: Publish<T>, value: T): void {
  const { key } = useShellData();
  useLayoutEffect(() => publish(key, value), [publish, key, value]);
  useLayoutEffect(() => () => publish(key, null), [publish, key]);
}
