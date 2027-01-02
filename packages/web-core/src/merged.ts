// The lists of several servers as one. A row is a server and one of its items, and rows sort by
// their time on this client's clock, so that a server whose clock is off takes its place among the
// others. Records stay as their server wrote them.

import { needsHttps, type BackendProtocol } from "./backendAddress";
import type { NeedsCounts, QueueEntry } from "./needsYou";
import { findServer, type SavedServer } from "./servers";
import { searchItems, sectionItems, type ItemRules } from "./sessionSections";
import { rankForSwitcher, type RankedEntry, type RankRules } from "./switcher";
import type { PendingAsk, SessionRecord } from "./types";

// A server as lists name it.
export interface ServerTag {
  // The device's key of the entry.
  key: string;
  // What links name it by.
  ref: string;
  name: string;
  // The address this tab reaches it at.
  host: string;
  // Its clock minus this client's, in ms.
  offset: number;
}

// Names one item among all servers': two servers can hold the same id.
export const rowKey = (serverKey: string, id: string): string => `${serverKey}/${id}`;

// A time a server wrote, on this client's clock.
export const clientTime = (server: ServerTag, iso: string): number => Date.parse(iso) - server.offset;

// Now on that server's clock, from now on this client's.
export const serverTime = (server: ServerTag, clientNow: number): number => clientNow + server.offset;

export interface SessionRow {
  server: ServerTag;
  session: SessionRecord;
  at: number;
  pinnedAt: number;
}

export const sessionRow = (server: ServerTag, session: SessionRecord): SessionRow => ({
  server,
  session,
  at: clientTime(server, session.last_event_at),
  pinnedAt: session.pinned_at ? clientTime(server, session.pinned_at) : 0,
});

export const sessionRowKey = (row: SessionRow): string => rowKey(row.server.key, row.session.id);

// The sessions of `rows` by server key, each server's in the order given.
export function sessionsByServer(rows: readonly SessionRow[]): ReadonlyMap<string, SessionRecord[]> {
  const byServer = new Map<string, SessionRecord[]>();
  for (const { server, session } of rows) {
    const held = byServer.get(server.key);
    if (held) held.push(session);
    else byServer.set(server.key, [session]);
  }
  return byServer;
}

// Newest first. One server's own rows order as that server's list does: the written time breaks
// a tie within a millisecond.
export function rowsByRecency(a: SessionRow, b: SessionRow): number {
  return (
    b.at - a.at ||
    a.server.key.localeCompare(b.server.key) ||
    b.session.last_event_at.localeCompare(a.session.last_event_at) ||
    b.session.id.localeCompare(a.session.id)
  );
}

export function rowsByPin(a: SessionRow, b: SessionRow): number {
  return b.pinnedAt - a.pinnedAt || a.server.key.localeCompare(b.server.key);
}

// `asks` holds the row keys of the sessions a pending ask shows under Needs you.
export function rowRules(asks: ReadonlySet<string>): RankRules<SessionRow> {
  const rules: ItemRules<SessionRow> = {
    session: (row) => row.session,
    needs: (row) => asks.has(sessionRowKey(row)),
    recency: rowsByRecency,
    pin: rowsByPin,
  };
  return { ...rules, key: sessionRowKey };
}

export const mergeSections = (rows: readonly SessionRow[], asks: ReadonlySet<string>) => sectionItems(rows, rowRules(asks));

export const searchRows = (rows: readonly SessionRow[], query: string) => searchItems(rows, rowRules(new Set()), query);

export const rankRows = (rows: readonly SessionRow[], asks: ReadonlySet<string>, query: string): RankedEntry<SessionRow>[] =>
  rankForSwitcher(rows, rowRules(asks), query);

// The switcher's ranked rows, then the older exited ones its history pages, none twice.
export function appendExited(ranked: readonly RankedEntry<SessionRow>[], older: readonly SessionRow[]): RankedEntry<SessionRow>[] {
  const known = new Set(ranked.map((entry) => sessionRowKey(entry.item)));
  return [
    ...ranked,
    ...older
      .filter((row) => !known.has(sessionRowKey(row)))
      .map((item): RankedEntry<SessionRow> => ({ item, section: "exited", positions: [] })),
  ];
}

// ─── Asks ───

export interface AskRowOf {
  server: ServerTag;
  ask: PendingAsk;
  at: number;
}

// Oldest first, as one server lists its own (docs/pending_asks.md).
export function mergeAsks(lists: readonly { server: ServerTag; asks: readonly PendingAsk[] }[]): AskRowOf[] {
  return lists
    .flatMap(({ server, asks }) => asks.map((ask) => ({ server, ask, at: clientTime(server, ask.created_at) })))
    .sort(
      (a, b) =>
        a.at - b.at ||
        a.server.key.localeCompare(b.server.key) ||
        a.ask.session_id.localeCompare(b.ask.session_id) ||
        a.ask.sequence - b.ask.sequence,
    );
}

export const askSessionKeys = (asks: readonly AskRowOf[]): Set<string> =>
  new Set(asks.map(({ server, ask }) => rowKey(server.key, ask.session_id)));

// ─── Exited ───

export interface ExitedPart {
  // The server's exited rows as its own list shows them: pinned first, newest first after.
  rows: SessionRow[];
  total: number;
}

// The newest `limit` of every server's exited sessions, pinned ones first, in `pinnedOrder`. Each
// part holds at least `limit` rows, or all its server has, so these are the newest of all; a server
// not yet read holds nothing back.
export function mergeExited(
  parts: readonly ExitedPart[],
  limit: number,
  pinnedOrder: (a: SessionRow, b: SessionRow) => number = rowsByPin,
): { rows: SessionRow[]; total: number } {
  const all = parts.flatMap((part) => part.rows);
  const pinned = all.filter((row) => row.session.pinned_at).sort(pinnedOrder);
  const rest = all.filter((row) => !row.session.pinned_at).sort(rowsByRecency);
  return { rows: [...pinned, ...rest].slice(0, limit), total: parts.reduce((sum, part) => sum + part.total, 0) };
}

// ─── Needs you ───

export interface MergedEntry {
  server: ServerTag;
  entry: QueueEntry;
  // Names the entry among all servers'.
  key: string;
}

// Each server's queue is already ordered; across servers the newest leads, with what the human has
// answered after the rest.
export function mergeQueues(parts: readonly { server: ServerTag; entries: readonly QueueEntry[] }[]): MergedEntry[] {
  const answered = ({ entry }: MergedEntry) => (entry.source === "board" && entry.answered ? 1 : 0);
  return parts
    .flatMap(({ server, entries }) => entries.map((entry) => ({ server, entry, key: rowKey(server.key, entry.key) })))
    .sort(
      (a, b) =>
        answered(a) - answered(b) ||
        clientTime(b.server, b.entry.time) - clientTime(a.server, a.entry.time) ||
        a.key.localeCompare(b.key),
    );
}

export function sumCounts(counts: readonly NeedsCounts[]): NeedsCounts {
  return counts.reduce(
    (sum, next) => ({
      all: sum.all + next.all,
      sessions: sum.sessions + next.sessions,
      inbox: sum.inbox + next.inbox,
      board: sum.board + next.board,
    }),
    { all: 0, sessions: 0, inbox: 0, board: 0 },
  );
}

// ─── Standing ───

// How long a server may leave its socket closed before its rows read as old.
export const AWAY_AFTER_MS = 5_000;

export type ServerStanding = "online" | "loading" | "away" | "needs-https" | "signed-out";

// A signed-in server's socket; one signed out of has none.
export interface StandingInput {
  // The socket is open.
  open: boolean;
  // The socket has opened, or a list has arrived, at least once.
  reached: boolean;
  // How long the socket has been closed.
  downMs: number;
  url: string;
  pageProtocol: BackendProtocol;
}

export function serverStanding({ open, reached, downMs, url, pageProtocol }: StandingInput): ServerStanding {
  if (open) return "online";
  if (downMs >= AWAY_AFTER_MS) return needsHttps(url, pageProtocol) ? "needs-https" : "away";
  return reached ? "online" : "loading";
}

// Whether a server's rows are old: shown dimmed, with a line that says why.
export const standingStale = (standing: ServerStanding): boolean => standing !== "online" && standing !== "loading";

// What a row of a server not heard from says in place of its state; null while its state is known.
export function staleWord(standing: ServerStanding): string | null {
  if (!standingStale(standing)) return null;
  return standing === "signed-out" ? "Signed out" : "Away";
}

export interface ServerTrouble {
  // Stands where the server's address would.
  word: string;
  sentence: string;
  // The way back.
  action: "retry" | "sign-in" | "edit";
}

// What is said of a server not heard from, and what helps; null for one that is there or being
// asked.
export function serverTrouble(standing: ServerStanding, name: string): ServerTrouble | null {
  switch (standing) {
    case "signed-out":
      return { word: "Signed out", sentence: `Signed out of ${name}.`, action: "sign-in" };
    case "away":
      return { word: "Not answering", sentence: `${name} is not answering.`, action: "retry" };
    case "needs-https":
      return { word: "Needs https", sentence: `This page is on https, so ${name} needs https too.`, action: "edit" };
    default:
      return null;
  }
}

// ─── The server button ───

export interface ShownServer {
  name: string;
  standing: ServerStanding;
}

export interface ServersButton {
  // "All servers", "2 of 3 servers", or the one shown, by its name.
  label: string;
  // The label where a phone has no room for it beside the sign: "2 of 3".
  short: string;
  // One server shown alone and heard from, whose lamp the button carries.
  lamp: boolean;
  // Shown servers whose rows are old.
  unavailable: number;
  // The sign says how many, unless one server stands alone on the button.
  counted: boolean;
  spoken: string;
}

// The button of a list over several servers, of the `saved` ones the device keeps.
export function serversButton(shown: readonly ShownServer[], saved: number): ServersButton {
  const alone = shown.length === 1 ? shown[0] : null;
  const some = alone || shown.length === saved ? null : `${shown.length} of ${saved}`;
  const label = alone ? alone.name : some ? `${some} servers` : "All servers";
  const unavailable = shown.filter((server) => standingStale(server.standing)).length;
  const word = alone ? staleWord(alone.standing)?.toLowerCase() : unavailable > 0 ? `${unavailable} unavailable` : null;
  return {
    label,
    short: some ?? label,
    lamp: alone !== null && unavailable === 0,
    unavailable,
    counted: alone === null,
    spoken: word ? `${label}, ${word}` : label,
  };
}

// ─── Routes ───

export type RouteServer<T> = { status: "found"; server: T } | { status: "pending" } | { status: "unknown" };

// Which saved server a page means: the one it holds (by key in `held`), signed out or not, until its
// link names another; else the one the link names; else, for a link that names none, the tab's.
// `mayStillSay` says whether a server signed in to without an id can still answer with one, so that
// a link naming it is not refused a moment before it does.
export function resolveRouteServer<T extends Pick<SavedServer, "id" | "key" | "token">>(
  ref: string | null,
  servers: readonly T[],
  tabKey: string | null,
  mayStillSay: (server: T) => boolean,
  held: string | null = null,
): RouteServer<T> {
  const kept = held === null ? undefined : servers.find((server) => server.key === held);
  if (kept && (ref === null || findServer(servers, ref)?.key === kept.key)) return { status: "found", server: kept };
  const found = ref ? findServer(servers, ref) : (servers.find((server) => server.key === tabKey) ?? null);
  if (found) return { status: "found", server: found };
  const awaited = Boolean(ref) && servers.some((server) => server.token && server.id === null && mayStillSay(server));
  return { status: awaited ? "pending" : "unknown" };
}

// ─── Naming a server ───

// A server beside anything else reads "<text> @ <server>", as agents address `id@server`. A row
// too narrow for it cuts the text and never this part.
export const serverSuffix = (server: string, after: boolean): string => `${after ? " " : ""}@ ${server}`;

