"use client";

// What the app reads from one server. `ShellScope` says which one the components under it mean;
// `server-connections` reads them all.

import { createContext, useContext, type ReactNode } from "react";

import type { BackendCatalog } from "@waypoint/web-core/backends";
import type { BoardGate } from "@waypoint/web-core/board";
import { ServerClockContext } from "@waypoint/web-core/hooks/useServerNow";
import type { LaunchTargetsState } from "@waypoint/web-core/hooks/useLaunchTargets";
import type { SessionsFeed } from "@waypoint/web-core/hooks/useSessionsFeed";
import type { ServerStanding } from "@waypoint/web-core/merged";
import type { NeedsCounts } from "@waypoint/web-core/needsYou";
import type { SavedServer } from "@waypoint/web-core/servers";
import type { ConnectionState } from "@waypoint/web-core/session/connection";
import type { SessionRecord } from "@waypoint/web-core/types";

export interface ShellData {
  // This device's key for the server's entry.
  key: string;
  // What links name the server by.
  serverRef: string;
  host: string;
  // Empty once the sign-in ran out.
  token: string;
  // This device's entry for the server.
  saved: SavedServer;
  standing: ServerStanding;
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
  // Null until read, and from a server too old to say.
  serverVersion: string | null;
}

// The feed changes on every session event, so it lives apart from ShellData, which
// the navigation reads for its counts.
export interface SessionsData extends SessionsFeed {
  // The sessions the home and the switcher list.
  visible: SessionRecord[];
  askSessionIds: ReadonlySet<string>;
}

const ShellDataContext = createContext<ShellData | null>(null);
const SessionsDataContext = createContext<SessionsData | null>(null);

export function useSessionsData(): SessionsData {
  const value = useContext(SessionsDataContext);
  if (!value) {
    throw new Error("useSessionsData needs a ServerScope");
  }
  return value;
}

export function useShellData(): ShellData {
  const value = useContext(ShellDataContext);
  if (!value) {
    throw new Error("useShellData needs a ServerScope");
  }
  return value;
}

export function ShellScope({ shell, sessions, children }: { shell: ShellData; sessions: SessionsData; children: ReactNode }) {
  return (
    <ShellDataContext.Provider value={shell}>
      <SessionsDataContext.Provider value={sessions}>
        <ServerClockContext.Provider value={shell.host}>{children}</ServerClockContext.Provider>
      </SessionsDataContext.Provider>
    </ShellDataContext.Provider>
  );
}
