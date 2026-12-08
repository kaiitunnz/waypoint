// Where turns start and end in a session's events. The boundaries come from the session
// status each event was recorded with; an event without one marks neither.

import type { EventRecord } from "../types";

const ACTIVE = new Set(["starting", "running", "waiting_input"]);
const ENDED = new Set(["idle", "interrupted", "error", "exited"]);
const CUT_SHORT = new Set(["interrupted", "error", "exited"]);
// Stored structured Claude Code events can record a mid-turn compaction as idle.
const COMPACTION_METHODS = new Set(["system.status", "system.compact_boundary"]);

const statusOf = (event: EventRecord): string => {
  const status = event.metadata?.status;
  return typeof status === "string" ? status : "";
};

function endsTurn(event: EventRecord): boolean {
  if (event.kind === "user_input") return false;
  // A question left open ends its turn as `waiting_input`.
  return event.metadata?.awaiting_answer === true || ENDED.has(statusOf(event));
}

// A message starts a turn whatever status it was recorded with.
export const isActivity = (event: EventRecord): boolean =>
  !endsTurn(event) && (event.kind === "user_input" || ACTIVE.has(statusOf(event)));

// The index of the last event before `before` that ended a turn, or -1.
export function lastTurnEnd(events: readonly EventRecord[], before = events.length): number {
  let next: EventRecord | null = null;
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index];
    if (isActivity(event)) {
      next = event;
      continue;
    }
    if (index >= before || !endsTurn(event)) continue;
    const compaction = COMPACTION_METHODS.has(String(event.metadata?.method));
    if (!compaction || next?.kind === "user_input") return index;
  }
  return -1;
}

// Where the turn holding `events[at]` starts: just past the end of the turn before it,
// or 0 where that end is not among the events. What a turn cut short still delivered
// belongs to no turn once a message follows.
export function turnStartIndex(events: readonly EventRecord[], at: number): number {
  const end = lastTurnEnd(events, at);
  if (end < 0 || !CUT_SHORT.has(statusOf(events[end]))) return end + 1;
  const message = events.findIndex((event, index) => index > end && index <= at && event.kind === "user_input");
  return message < 0 ? end + 1 : message;
}

// Whether `events[at]` starts a turn. What a turn cut short delivers afterwards does not,
// even before the message that follows it.
export function startsTurn(events: readonly EventRecord[], at: number): boolean {
  if (turnStartIndex(events, at) !== at) return false;
  const end = lastTurnEnd(events, at);
  return end < 0 || !CUT_SHORT.has(statusOf(events[end])) || events[at].kind === "user_input";
}
