"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

import { fetchServerInfo } from "@waypoint/web-core/api";
import { useBackendCatalog, type BackendCatalog } from "@waypoint/web-core/backends";
import type { BoardGate } from "@waypoint/web-core/board";
import { useBoardGates } from "@waypoint/web-core/hooks/useBoardGates";
import { useInboxCount } from "@waypoint/web-core/hooks/useInboxCount";
import { useLaunchTargets, type LaunchTargetsState } from "@waypoint/web-core/hooks/useLaunchTargets";
import { useSessionsFeed, type SessionsFeed } from "@waypoint/web-core/hooks/useSessionsFeed";
import type { ConnectionState } from "@waypoint/web-core/session/connection";
import { needsCounts, type NeedsCounts } from "@waypoint/web-core/needsYou";
import { pendingAsksCount } from "@waypoint/web-core/pendingAsks";
import { serverStore, type SavedServer } from "@waypoint/web-core/servers";
import { visibleSessions } from "@waypoint/web-core/sessionSections";
import type { ServerInfo, SessionRecord } from "@waypoint/web-core/types";

import { useGiveServerName } from "@/lib/useGiveServerName";

export interface ShellData {
  host: string;
  token: string;
  // This device's entry for the server on screen.
  saved: SavedServer;
  // Pending asks, open inbox items and board gates: everything waiting on the human.
  waiting: NeedsCounts;
  // Null until first read.
  gates: BoardGate[] | null;
  // The latest read of the gates did not reach every manager.
  gatesFailed: boolean;
  retryGates: () => void;
  connection: ConnectionState;
  launchTargets: LaunchTargetsState;
  // Read once here for the surfaces that repeat per session.
  catalog: BackendCatalog;
  // The server's id, name and version; null until read, and from a server too old to say.
  server: ServerInfo | null;
}

const ShellDataContext = createContext<ShellData | null>(null);

// The feed changes on every session event, so it lives apart from ShellData, which
// the navigation reads for its counts.
export interface SessionsData extends SessionsFeed {
  // The sessions the home and the switcher list.
  visible: SessionRecord[];
  askSessionIds: ReadonlySet<string>;
}

const SessionsDataContext = createContext<SessionsData | null>(null);

export function useSessionsData(): SessionsData {
  const value = useContext(SessionsDataContext);
  if (!value) {
    throw new Error("useSessionsData needs a ShellDataProvider");
  }
  return value;
}

export function useShellData(): ShellData {
  const value = useContext(ShellDataContext);
  if (!value) {
    throw new Error("useShellData needs a ShellDataProvider");
  }
  return value;
}

// What the server says of itself, which the device's list records.
function useServerInfo(host: string, token: string): ServerInfo | null {
  const [server, setServer] = useState<ServerInfo | null>(null);
  const record = useCallback(
    (info: ServerInfo) => {
      serverStore.identify(token, info);
      setServer(info);
    },
    [token],
  );
  const giveName = useGiveServerName();
  useEffect(() => {
    let active = true;
    fetchServerInfo(host, token)
      // Unread, the list keeps what it had, and the next visit asks again.
      .catch(() => undefined)
      .then((info) => {
        if (active && info) record(info);
        const typed = serverStore.takeRename(token, info);
        if (typed) void giveName(host, token, typed, record);
      });
    return () => {
      active = false;
    };
  }, [host, token, record, giveName]);
  return server;
}

// Mounted once per signed-in host, so route changes keep its sockets and counts.
export function ShellDataProvider({
  host,
  token,
  saved,
  children,
}: {
  host: string;
  token: string;
  saved: SavedServer;
  children: ReactNode;
}) {
  const inboxCount = useInboxCount(host, token);
  const feed = useSessionsFeed(host, token);
  const launchTargets = useLaunchTargets(host, token);
  const catalog = useBackendCatalog(host, token, null);
  const server = useServerInfo(host, token);
  const {
    gates,
    failed: gatesFailed,
    retry: retryGates,
  } = useBoardGates(host, token, feed.boardRevision + feed.inboxRevision);
  const asks = pendingAsksCount(feed.pendingAsks);
  const waiting = useMemo(() => needsCounts(asks, inboxCount, gates ?? []), [asks, inboxCount, gates]);
  const { connection } = feed;

  const shell = useMemo(
    () => ({ host, token, saved, waiting, gates, gatesFailed, retryGates, connection, launchTargets, catalog, server }),
    [host, token, saved, waiting, gates, gatesFailed, retryGates, connection, launchTargets, catalog, server],
  );
  const sessions = useMemo<SessionsData>(
    () => ({
      ...feed,
      visible: visibleSessions(feed.sessions ?? []),
      askSessionIds: new Set((feed.pendingAsks?.items ?? []).map((ask) => ask.session_id)),
    }),
    [feed],
  );
  return (
    <ShellDataContext.Provider value={shell}>
      <SessionsDataContext.Provider value={sessions}>{children}</SessionsDataContext.Provider>
    </ShellDataContext.Provider>
  );
}
