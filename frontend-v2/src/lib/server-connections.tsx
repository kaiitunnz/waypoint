"use client";

// One connection per signed-in server, each keeping what it reads under the server's key, where any
// part of the app reads it: through a `ServerScope` for one server, or all of them at once.

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";

import { fetchServerInfo } from "@waypoint/web-core/api";
import { useBackendCatalog } from "@waypoint/web-core/backends";
import { useBoardGates } from "@waypoint/web-core/hooks/useBoardGates";
import { useLaunchTargets } from "@waypoint/web-core/hooks/useLaunchTargets";
import { useServerStanding } from "@waypoint/web-core/hooks/useServerStanding";
import { useSessionsFeed } from "@waypoint/web-core/hooks/useSessionsFeed";
import { sumCounts } from "@waypoint/web-core/merged";
import { needsCounts, type NeedsCounts } from "@waypoint/web-core/needsYou";
import { pendingAsksCount } from "@waypoint/web-core/pendingAsks";
import { selectServerClock } from "@waypoint/web-core/serverClock";
import { lastSignedIn, serverRef, serverStore, type SavedServer } from "@waypoint/web-core/servers";
import { visibleSessions } from "@waypoint/web-core/sessionSections";

import { useAuth } from "@/lib/auth";
import { usePointerUI } from "@/lib/layout";
import type { SessionsData, ShellData } from "@/lib/shell-data";
import { useGiveServerName } from "@/lib/useGiveServerName";

export interface ServerData {
  shell: ShellData;
  sessions: SessionsData;
  // The server has been asked who it is, and has answered or failed to.
  identified: boolean;
  // Counts the server's connections: what reads its lists starts over with each.
  generation: number;
}

const NONE: ReadonlyMap<string, ServerData> = new Map();
let held = NONE;
// The server a page is open on, whose clock then answers where none is named.
let pageHost: string | null = null;
const listeners = new Set<() => void>();

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function emit(): void {
  for (const listener of listeners) listener();
}

function publish(key: string, data: ServerData): void {
  held = new Map(held).set(key, data);
  emit();
}

// Keeps what was read of the servers still listed. One signed out of keeps its last rows.
function retain(servers: readonly { key: string; signedIn: boolean }[]): void {
  const next = new Map<string, ServerData>();
  let changed = false;
  for (const { key, signedIn } of servers) {
    const data = held.get(key);
    if (!data) continue;
    const ranOut = !signedIn && data.shell.standing !== "signed-out";
    next.set(key, ranOut ? { ...data, shell: { ...data.shell, token: "", standing: "signed-out" } } : data);
    changed ||= ranOut;
  }
  if (!changed && next.size === held.size) return;
  held = next;
  emit();
}

// Undefined until the server's connection has published.
export function useServerData(key: string | null): ServerData | undefined {
  return useSyncExternalStore(
    subscribe,
    () => (key === null ? undefined : held.get(key)),
    () => undefined,
  );
}

export function useAllServerData(): ReadonlyMap<string, ServerData> {
  return useSyncExternalStore(
    subscribe,
    () => held,
    () => NONE,
  );
}

const NOTHING_WAITING: NeedsCounts = { all: 0, sessions: 0, inbox: 0, board: 0 };
let waiting = NOTHING_WAITING;

// The same object for as long as it counts the same: the navigation reads it.
function waitingEverywhere(): NeedsCounts {
  const next = sumCounts([...held.values()].map((data) => data.shell.waiting));
  if (next.all !== waiting.all || next.sessions !== waiting.sessions || next.inbox !== waiting.inbox || next.board !== waiting.board) {
    waiting = next;
  }
  return waiting;
}

// Everything waiting on the human, on every server.
export function useWaitingEverywhere(): NeedsCounts {
  return useSyncExternalStore(subscribe, waitingEverywhere, () => NOTHING_WAITING);
}

function askingEverywhere(): number {
  let count = 0;
  for (const data of held.values()) count += data.sessions.askSessionIds.size;
  return count;
}

// How many sessions, on every server, are waiting for an answer.
export function useAskingSessions(): number {
  return useSyncExternalStore(subscribe, askingEverywhere, () => 0);
}

// The server the app stands on where a page names none: the tab's, else the one used last of the
// others signed in; null with no sign-in at all.
export function useDefaultServer(): SavedServer | null {
  const { servers, current, token } = useAuth();
  // A tab can be refused where another still reaches the same server, which the tab itself cannot.
  return current && token ? current : lastSignedIn(servers.filter((server) => server.key !== current?.key));
}

// Has `serverNow()` answer for `host` while a page of that server's is up.
export function usePageClock(host: string): void {
  useLayoutEffect(() => {
    pageHost = host;
    emit();
    return () => {
      pageHost = null;
      emit();
    };
  }, [host]);
}

export function ServerClock({ host }: { host: string }) {
  const open = useSyncExternalStore(
    subscribe,
    () => pageHost,
    () => null,
  );
  useLayoutEffect(() => {
    selectServerClock(open ?? host);
  }, [open, host]);
  return null;
}

// Records in the device's list what the server says of itself, gives it the name held for it, and
// returns its version.
function useServerIdentity(host: string, token: string): { version: string | null; identified: boolean } {
  const [answer, setAnswer] = useState({ version: null as string | null, identified: false });
  const giveName = useGiveServerName();
  useEffect(() => {
    let active = true;
    fetchServerInfo(host, token)
      // Unread, the list keeps what it had, and the next visit asks again.
      .catch(() => undefined)
      .then((info) => {
        if (active) {
          if (info) serverStore.identify(token, info);
          setAnswer({ version: info?.version ?? null, identified: true });
        }
        const typed = serverStore.takeRename(token, info);
        if (typed) void giveName(host, token, typed);
      });
    return () => {
      active = false;
    };
  }, [host, token, giveName]);
  return answer;
}

interface ConnectionProps {
  server: SavedServer;
  host: string;
  token: string;
}

function Connection({ server, host, token, generation, onLateOpen }: ConnectionProps & { generation: number; onLateOpen?: () => void }) {
  const pointer = usePointerUI();
  const feed = useSessionsFeed(host, token, { pauseWhenHidden: !pointer });
  const launchTargets = useLaunchTargets(host, token);
  const catalog = useBackendCatalog(host, token, null);
  const { version: serverVersion, identified } = useServerIdentity(host, token);
  const { gates, failed: gatesFailed, retry: retryGates } = useBoardGates(host, token, feed.boardRevision + feed.inboxRevision);
  const asks = pendingAsksCount(feed.pendingAsks);
  const waiting = useMemo(() => needsCounts(asks, feed.inboxCount, gates ?? []), [asks, feed.inboxCount, gates]);
  const { connection } = feed;
  const standing = useServerStanding(connection, feed.sessions !== null, host);

  // A server that was away when first asked answers none of what is read once: it is read again.
  const opened = useRef(false);
  const failed = useRef(false);
  useEffect(() => {
    if (connection === "reconnecting" && !opened.current) failed.current = true;
    if (connection !== "open") return;
    if (!opened.current && failed.current) onLateOpen?.();
    opened.current = true;
  }, [connection, onLateOpen]);

  const shell = useMemo<ShellData>(
    () => ({ key: server.key, serverRef: serverRef(server), host, token, saved: server, standing, waiting, gates, gatesFailed, retryGates, connection, launchTargets, catalog, serverVersion }),
    [server, host, token, standing, waiting, gates, gatesFailed, retryGates, connection, launchTargets, catalog, serverVersion],
  );
  const sessions = useMemo<SessionsData>(
    () => ({
      ...feed,
      visible: visibleSessions(feed.sessions ?? []),
      askSessionIds: new Set((feed.pendingAsks?.items ?? []).map((ask) => ask.session_id)),
    }),
    [feed],
  );
  useLayoutEffect(() => publish(server.key, { shell, sessions, identified, generation }), [server.key, shell, sessions, identified, generation]);
  return null;
}

function ServerConnection(props: ConnectionProps) {
  const [generation, setGeneration] = useState(0);
  const startOver = useCallback(() => setGeneration(1), []);
  return <Connection key={generation} {...props} generation={generation} onLateOpen={generation === 0 ? startOver : undefined} />;
}

// Where and with what each kept server is reached. The tab reaches its own where it was left, with
// the sign-in that holds there.
export function useServerTargets(): ConnectionProps[] {
  const { servers, current, host, token } = useAuth();
  return useMemo(
    () =>
      servers.map((server) =>
        server.key === current?.key ? { server, host, token } : { server, host: server.url, token: server.token },
      ),
    [servers, current, host, token],
  );
}

export function ServerConnections() {
  const targets = useServerTargets();
  useLayoutEffect(() => {
    retain(targets.map((target) => ({ key: target.server.key, signedIn: target.token !== "" })));
  }, [targets]);
  return targets
    .filter((target) => target.token)
    .map((target) => <ServerConnection key={`${target.server.key} ${target.host} ${target.token}`} {...target} />);
}
