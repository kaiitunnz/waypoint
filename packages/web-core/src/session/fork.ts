// Where a fork of a session can start and end, the messages it can be cut at, and what a fork's
// page says of itself.
import type { EventRecord, ForkEnd, ForkOptions, ForkPoints, SessionStatus } from "../types";
import { cardKindOf } from "./cardKind";

const ORIGIN_METHOD = "waypoint.fork_origin";
const SUMMARY_METHOD = "waypoint.fork_summary";
const FAILED_METHOD = "waypoint.fork_failed";
const COMPACT_COMMAND = "/compact";
// Starts the note older servers left on a message the agent did not take, naming none.
const NOT_DELIVERED_TEXT = "Message not delivered";

// A start that is not a message. "nothing" keeps none of the conversation.
export type ForkStartChoice = "beginning" | "compaction" | "summary" | "nothing";

// Where a fork starts: a choice, or the sequence of one of the human's messages.
export type ForkFrom = ForkStartChoice | number;

export const FORK_START_LABELS: Record<ForkStartChoice, string> = {
  beginning: "Beginning",
  compaction: "Last compaction",
  summary: "New summary",
  nothing: "Nothing",
};

export const FORK_END_NOW_LABEL = "Now";

// The messages the agent never took: those its notes name, or the one before a note that
// names none.
function neverTaken(events: EventRecord[]): Set<number> {
  const found = new Set<number>();
  let message: number | null = null;
  for (const event of events) {
    if (event.kind === "user_input") message = event.sequence;
    if (event.kind !== "system_note") continue;
    const named = event.metadata?.not_delivered ?? event.metadata?.user_shell_refused;
    if (typeof named === "number") found.add(named);
    else if (message !== null && event.text.startsWith(NOT_DELIVERED_TEXT)) found.add(message);
  }
  return found;
}

export type ForkableMessages = ReadonlySet<number>;

// The sequences of the messages, the human's and the agent's, that a fork can be cut at. A
// compaction command is not one: the compaction stands for it.
export function forkableMessages(events: EventRecord[], options: ForkOptions | null): ForkableMessages {
  const from = options?.messages?.from_sequence;
  if (from === undefined) return new Set();
  const skipped = neverTaken(events);
  return new Set(
    events
      .filter((event) => {
        const kind = cardKindOf(event);
        return (
          (kind === "agent_message" || (kind === "user_message" && !isCompactCommand(event.text))) &&
          event.sequence >= from &&
          !skipped.has(event.sequence)
        );
      })
      .map((event) => event.sequence),
  );
}

// Whether messages before those held can be forked at.
export function olderForkMessages(events: EventRecord[], options: ForkOptions | null): boolean {
  const from = options?.messages?.from_sequence;
  const oldest = events[0];
  return from !== undefined && oldest !== undefined && oldest.sequence > from;
}

export interface ForkPoint {
  sequence: number;
  ts: string;
  text: string;
}

// The human's messages a fork can be cut at, the newest first.
export function forkMessages(events: EventRecord[], options: ForkOptions | null): ForkPoint[] {
  const forkable = forkableMessages(events, options);
  return events
    .filter((event) => forkable.has(event.sequence) && cardKindOf(event) === "user_message")
    .map(({ sequence, ts, text }) => ({ sequence, ts, text }))
    .reverse();
}

function isCompactCommand(text: string): boolean {
  return text === COMPACT_COMMAND || text.startsWith(`${COMPACT_COMMAND} `);
}

// A message as one line of plain text.
export function oneLine(text: string): string {
  return text.replace(/[`\s]+/g, " ").trim();
}

export function sameEnd(a: ForkEnd | null, b: ForkEnd | null): boolean {
  if (!a || !b) return a === b;
  if (a.kind === "compaction" || b.kind === "compaction") return a.kind === b.kind;
  return a.kind === b.kind && a.sequence === b.sequence;
}

export type ForkEndRow = { kind: "message"; point: ForkPoint } | { kind: "compaction"; at: string | null };

// What a fork can end at besides now, the newest first, the compaction between the messages it
// divides.
export function forkEndRows(events: EventRecord[], options: ForkOptions | null): ForkEndRow[] {
  const rows: ForkEndRow[] = forkMessages(events, options).map((point) => ({ kind: "message", point }));
  const compaction = options?.compaction;
  if (!compaction?.ends) return rows;
  const older = rows.findIndex((row) => row.kind === "message" && !cameAfter(row.point.ts, compaction.at));
  rows.splice(older < 0 ? rows.length : older, 0, { kind: "compaction", at: compaction.at });
  return rows;
}

function cameAfter(ts: string, at: string | null): boolean {
  return at !== null && Date.parse(ts) > Date.parse(at);
}

// Whether a fork ending at ``end``, ``null`` for now, keeps anything the last compaction does
// not already sum up: it ends at it or after it.
function reachesCompaction(at: string | null, end: ForkEnd | null, events: EventRecord[]): boolean {
  if (!end || end.kind === "compaction") return true;
  const message = events.find((event) => event.sequence === end.sequence);
  return message !== undefined && cameAfter(message.ts, at);
}

// The named starts to list for a fork that ends at ``end``. The last compaction is one only
// for an end after it.
export function forkStartChoices(options: ForkOptions | null, end: ForkEnd | null, events: EventRecord[]): ForkStartChoice[] {
  const compaction = options?.compaction;
  return [
    "beginning",
    ...(compaction && reachesCompaction(compaction.at, end, events) ? (["compaction"] as const) : []),
    ...(options?.summary ? (["summary"] as const) : []),
    ...(options?.whole_only ? [] : (["nothing"] as const)),
  ];
}

// The messages a fork that ends at ``end`` can start at, the newest first: none past the end,
// and, for an end after the last compaction, none before it. A compaction with no time could be
// anywhere; the server checks the start against it.
export function forkStartMessages(options: ForkOptions | null, end: ForkEnd | null, events: EventRecord[]): ForkPoint[] {
  if (!options?.messages || end?.kind === "compaction") return [];
  const at = options.compaction?.at ?? null;
  const since = at !== null && reachesCompaction(at, end, events) ? at : null;
  return forkMessages(events, options).filter(
    (point) =>
      (!end || (end.kind === "through" ? point.sequence <= end.sequence : point.sequence < end.sequence)) &&
      (since === null || cameAfter(point.ts, since)),
  );
}

// Whether messages older than those held could add a start: after the last compaction none can,
// once one from before it is held.
export function olderForkStarts(options: ForkOptions | null, end: ForkEnd | null, events: EventRecord[]): boolean {
  if (!options?.messages || end?.kind === "compaction") return false;
  const at = options.compaction?.at ?? null;
  const oldest = events[0];
  return at === null || !oldest || !reachesCompaction(at, end, events) || cameAfter(oldest.ts, at);
}

export function defaultForkStart(options: ForkOptions | null, end: ForkEnd | null, events: EventRecord[]): ForkStartChoice {
  return forkStartChoices(options, end, events).includes("compaction") ? "compaction" : "beginning";
}

// ``from`` while an end at ``end`` still takes it, else where the dialog starts.
export function keptForkStart(from: ForkFrom, options: ForkOptions | null, end: ForkEnd | null, events: EventRecord[]): ForkFrom {
  const offered =
    typeof from === "number"
      ? forkStartMessages(options, end, events).some((point) => point.sequence === from)
      : forkStartChoices(options, end, events).includes(from);
  return offered ? from : defaultForkStart(options, end, events);
}

// The request's points; none is a fork of everything. ``focus`` goes only to a summary that
// takes one.
export function forkPoints(from: ForkFrom, end: ForkEnd | null, options: ForkOptions | null, focus = ""): ForkPoints | undefined {
  // "Nothing" takes no end.
  if (from === "nothing") return { start: { kind: "nothing" } };
  const points: ForkPoints = {};
  if (typeof from === "number") points.start = { kind: "message", sequence: from };
  if (from === "compaction") points.start = { kind: "compaction" };
  if (from === "summary") points.start = { kind: "summary", focus: options?.summary?.focus ? focus.trim() : "" };
  if (end) points.end = end;
  return points.start || points.end ? points : undefined;
}

// What a message's own menu asks for: its turn and what follows ("from"), or its turn as the
// end ("through") or the turns before it ("before"), both from the default start.
export function forkPointsAt(kind: "from" | "through" | "before", sequence: number, options: ForkOptions | null, events: EventRecord[]): ForkPoints | undefined {
  if (kind === "from") return forkPoints(sequence, null, options);
  const end: ForkEnd = { kind, sequence };
  return forkPoints(defaultForkStart(options, end, events), end, options);
}

export type ForkNoteKind = "origin" | "summary" | "failed";

export function forkNoteKind(event: EventRecord): ForkNoteKind | null {
  switch (event.metadata?.method) {
    case ORIGIN_METHOD:
      return "origin";
    case SUMMARY_METHOD:
      return "summary";
    case FAILED_METHOD:
      return "failed";
    default:
      return null;
  }
}

// Whether a summary note's compaction also kept messages that the page does not show.
export function summaryKeepsMore(event: EventRecord): boolean {
  return event.metadata?.keeps_more === true;
}

// An origin note's two lines: the session it came from, and where it was cut.
export function forkOriginLines(text: string): { from: string; detail: string | null } {
  const split = text.indexOf("” · ");
  return split < 0 ? { from: text, detail: null } : { from: text.slice(0, split + 1), detail: text.slice(split + 4) };
}

// A new fork waits for its summary: its origin note says one is coming, no note of it has
// followed, and nothing was sent after the command that asks for it.
export function isSummarizing(events: EventRecord[], status: SessionStatus): boolean {
  if (status !== "running" && status !== "starting") return false;
  let coming = false;
  let sent = 0;
  for (const event of events) {
    const kind = forkNoteKind(event);
    if (kind === "origin") {
      coming = event.metadata.summary_coming === true;
      sent = 0;
    } else if (kind) {
      coming = false;
    } else if (coming && event.kind === "user_input") {
      sent += 1;
    }
  }
  return coming && sent <= 1;
}
