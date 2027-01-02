import { matchesQuery, parseQuery } from "./search";
import { SESSION_SEARCH_FIELDS } from "./sessionHistory";
import type { SessionRecord } from "./types";

// Sources the home never lists (each has its own surface or is ephemeral).
export const HOME_HIDDEN_SOURCES = ["assistant", "telemetry"] as const;

export function visibleSessions(sessions: SessionRecord[]): SessionRecord[] {
  return sessions.filter(
    (session) => !(HOME_HIDDEN_SOURCES as readonly string[]).includes(session.source),
  );
}

// How a list reads its items, so that rows of several servers sort as one server's sessions do.
export interface ItemRules<T> {
  session: (item: T) => SessionRecord;
  // The session's pending ask shows it under Needs you.
  needs: (item: T) => boolean;
  recency: (a: T, b: T) => number;
  pin: (a: T, b: T) => number;
}

export function sectionItems<T>(items: readonly T[], { session, needs, recency, pin }: ItemRules<T>) {
  const pinned: T[] = [];
  const live: T[] = [];
  const pinnedExited: T[] = [];
  const exited: T[] = [];
  for (const item of items) {
    const { status, pinned_at } = session(item);
    if (status === "exited") (pinned_at ? pinnedExited : exited).push(item);
    else if (pinned_at) pinned.push(item);
    else if (!needs(item)) live.push(item);
  }
  pinned.sort(pin);
  live.sort(recency);
  pinnedExited.sort(pin);
  exited.sort(recency);
  return { pinned, live, pinnedExited, exited };
}

// The session query syntax (fields, quotes, regex, OR) over the items in hand.
export function searchItems<T>(items: readonly T[], { session, recency }: Pick<ItemRules<T>, "session" | "recency">, query: string) {
  const terms = parseQuery(query);
  const matches = items.filter((item) => matchesQuery(session(item), terms, SESSION_SEARCH_FIELDS));
  return {
    lead: matches.filter((item) => session(item).pinned_at).sort(recency),
    rest: matches.filter((item) => !session(item).pinned_at).sort(recency),
  };
}
