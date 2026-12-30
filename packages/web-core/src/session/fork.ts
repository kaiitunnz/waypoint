// What a fork of a session can keep, which messages it can be cut at, and what a fork's page says
// of itself.
import type { EventRecord, ForkOptions, SessionStatus } from "../types";
import { cardKindOf } from "./cardKind";

const ORIGIN_METHOD = "waypoint.fork_origin";
const SUMMARY_METHOD = "waypoint.fork_summary";
const FAILED_METHOD = "waypoint.fork_failed";

export type ForkChoice = "everything" | "through" | "compaction" | "summary" | "nothing";

export const FORK_CHOICE_LABELS: Record<ForkChoice, string> = {
  everything: "Everything",
  through: "Up to a message",
  compaction: "Last compaction",
  summary: "New summary",
  nothing: "Nothing",
};

// The choices to list. Everything and nothing need nothing of the session.
export function forkChoices(options: ForkOptions | null): ForkChoice[] {
  return [
    "everything",
    ...(options?.through ? (["through"] as const) : []),
    ...(options?.compaction ? (["compaction"] as const) : []),
    ...(options?.summary ? (["summary"] as const) : []),
    "nothing",
  ];
}

export function defaultForkChoice(options: ForkOptions | null): ForkChoice {
  return options?.compaction ? "compaction" : "everything";
}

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
  const from = options?.through?.from_sequence;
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

// The human's messages a fork can be cut at, the newest first.
export function forkMessages(events: EventRecord[], options: ForkOptions | null): ForkPoint[] {
  const forkable = forkableMessages(events, options);
  return events
    .filter((event) => forkable.has(event.sequence) && cardKindOf(event) === "user_message")
    .map(({ sequence, ts, text }) => ({ sequence, ts, text }))
    .reverse();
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
