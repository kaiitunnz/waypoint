// Where a fork of a session can start and end, the messages it can be cut at, and what a fork's
// page says of itself.
import type { EventRecord, ForkEnd, ForkOptions, ForkPoints, SessionStatus } from "../types";
import { cardKindOf } from "./cardKind";

const ORIGIN_METHOD = "waypoint.fork_origin";
const SUMMARY_METHOD = "waypoint.fork_summary";
const FAILED_METHOD = "waypoint.fork_failed";
const COMPACT_COMMAND = "/compact";

export type ForkStartChoice = "beginning" | "compaction" | "summary";

export const FORK_START_LABELS: Record<ForkStartChoice, string> = {
  beginning: "Beginning",
  compaction: "Last compaction",
  summary: "New summary",
};

export const FORK_END_NOW_LABEL = "Now";

// The messages the agent never took, by the sequences its notes name.
function neverTaken(events: EventRecord[]): Set<number> {
  const found = new Set<number>();
  for (const event of events) {
    for (const key of ["not_delivered", "user_shell_refused"]) {
      const sequence = event.metadata?.[key];
      if (typeof sequence === "number") found.add(sequence);
    }
  }
  return found;
}

export type ForkableMessages = ReadonlySet<number>;

// The sequences of the messages, the human's and the agent's, that a fork can be cut at.
export function forkableMessages(events: EventRecord[], options: ForkOptions | null): ForkableMessages {
  const from = options?.messages?.from_sequence;
  if (from === undefined) return new Set();
  const skipped = neverTaken(events);
  return new Set(
    events
      .filter((event) => {
        const kind = cardKindOf(event);
        return (kind === "user_message" || kind === "agent_message") && event.sequence >= from && !skipped.has(event.sequence);
      })
      .map((event) => event.sequence),
  );
}

export interface ForkPoint {
  sequence: number;
  ts: string;
  text: string;
}

// The human's messages a fork can be cut at, the newest first. A compaction command is not one:
// the compaction stands for it.
export function forkMessages(events: EventRecord[], options: ForkOptions | null): ForkPoint[] {
  const forkable = forkableMessages(events, options);
  return events
    .filter((event) => forkable.has(event.sequence) && cardKindOf(event) === "user_message" && !isCompactCommand(event.text))
    .map(({ sequence, ts, text }) => ({ sequence, ts, text }))
    .reverse();
}

function isCompactCommand(text: string): boolean {
  return text === COMPACT_COMMAND || text.startsWith(`${COMPACT_COMMAND} `);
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

// The starts to list for a fork that ends at ``end``, ``null`` for now. The last compaction is
// one only for an end after it.
export function forkStartChoices(options: ForkOptions | null, end: ForkEnd | null, events: EventRecord[]): ForkStartChoice[] {
  const compaction = options?.compaction;
  let fromCompaction = Boolean(compaction);
  if (compaction && end && end.kind !== "compaction") {
    const message = events.find((event) => event.sequence === end.sequence);
    fromCompaction = message !== undefined && cameAfter(message.ts, compaction.at);
  }
  return ["beginning", ...(fromCompaction ? (["compaction"] as const) : []), ...(options?.summary ? (["summary"] as const) : [])];
}

export function defaultForkStart(options: ForkOptions | null, end: ForkEnd | null, events: EventRecord[]): ForkStartChoice {
  return forkStartChoices(options, end, events).includes("compaction") ? "compaction" : "beginning";
}

// The request's points; none is a fork of everything. ``focus`` goes only to a summary that
// takes one.
export function forkPoints(start: ForkStartChoice, end: ForkEnd | null, options: ForkOptions | null, focus = ""): ForkPoints | undefined {
  const points: ForkPoints = {};
  if (start === "compaction") points.start = { kind: "compaction" };
  if (start === "summary") points.start = { kind: "summary", focus: options?.summary?.focus ? focus.trim() : "" };
  if (end) points.end = end;
  return points.start || points.end ? points : undefined;
}

// What a message's own menu asks for: its turn as the end ("through"), or the turns before it
// ("before", to edit the message in a fork), starting where the dialog would.
export function forkPointsAt(kind: "through" | "before", sequence: number, options: ForkOptions | null, events: EventRecord[]): ForkPoints | undefined {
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
