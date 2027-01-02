// One server's lists read through the merge of several, for tests of what the two share.

import { mergeSections, rankRows, rowKey, searchRows, sessionRow, type ServerTag, type SessionRow } from "./merged";
import type { SessionRecord } from "./types";

const SERVER: ServerTag = { key: "only", ref: "only", name: "only", host: "", offset: 0 };

const rows = (sessions: readonly SessionRecord[]) => sessions.map((session) => sessionRow(SERVER, session));
const keys = (ids: ReadonlySet<string>) => new Set([...ids].map((id) => rowKey(SERVER.key, id)));
const records = (list: readonly SessionRow[]) => list.map((row) => row.session);

export function buildSections(sessions: readonly SessionRecord[], asks: ReadonlySet<string>) {
  const { pinned, live, pinnedExited, exited } = mergeSections(rows(sessions), keys(asks));
  return { pinned: records(pinned), live: records(live), pinnedExited: records(pinnedExited), exited: records(exited) };
}

export function searchSessions(sessions: readonly SessionRecord[], query: string) {
  const { lead, rest } = searchRows(rows(sessions), query);
  return { lead: records(lead), rest: records(rest) };
}

export const rankSessions = (sessions: readonly SessionRecord[], asks: ReadonlySet<string>, query: string) =>
  rankRows(rows(sessions), keys(asks), query).map(({ item, section, positions }) => ({ session: item.session, section, positions }));
