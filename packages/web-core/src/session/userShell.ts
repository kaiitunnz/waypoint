import { asRecord, readToolName } from "../events";
import type { EventRecord } from "../types";
import type { LeafItem, ToolPair } from "./transcript";

// The tool name of a command the human ran in a session: the agent's own call
// and result of it, which every agent records alike.
export const USER_SHELL_TOOL = "UserShell";

// A command that has not ended is `waiting` (sent, not yet run by the agent) or
// `running`. It ends `done` or `failed` once its result says so, or `finished`
// where the agent reports no outcome (Claude's terminal), `not_run` where the
// server refused it, `sent` where the agent took it but its stream shows nothing
// of it, and `ended` where its session exited before it did.
export type UserShellState = "waiting" | "running" | "done" | "failed" | "finished" | "not_run" | "sent" | "ended";

export interface UserShellView {
  command: string;
  // The session that sent the command, where it was not the human.
  sender: string | null;
  output: string;
  state: UserShellState;
  // What the server said of a command that did not run or whose output is unseen.
  reason: string | null;
  // Where the agent reports one.
  exitCode: number | null;
  durationMs: number | null;
}

// Whether an event is a human's command, the call or the result.
export function isUserShellEvent(event: EventRecord | null | undefined): boolean {
  return (
    !!event &&
    (event.kind === "tool_call" || event.kind === "tool_result") &&
    readToolName(event) === USER_SHELL_TOOL
  );
}

export function isUserShellPair(pair: ToolPair): boolean {
  return isUserShellEvent(pair.call) || isUserShellEvent(pair.result);
}

// The session that sent a command another session ran, as its message names it.
export interface ShellSender {
  id: string;
  title: string | null;
}

function shellSender(event: EventRecord): ShellSender | null {
  const id = event.metadata?.sender_session_id;
  if (typeof id !== "string" || !id) return null;
  const title = event.metadata?.sender_title;
  return { id, title: typeof title === "string" && title ? title : null };
}

function senderLabel(sender: ShellSender | null): string | null {
  return sender ? (sender.title ?? sender.id) : null;
}

// The `!command` message the server records when a command is sent from Waypoint.
export function isSentShell(event: EventRecord): boolean {
  return event.kind === "user_input" && event.metadata?.user_shell === true;
}

// What the server noted of a command sent from Waypoint that the agent's stream
// does not show: it `refused` it, or took it but `unseen` stays its output.
export interface ShellNote {
  kind: "refused" | "unseen";
  reason: string;
}

function noteOf(event: EventRecord): { kind: ShellNote["kind"]; sequence: number } | null {
  const refused = event.metadata?.user_shell_refused;
  if (typeof refused === "number") return { kind: "refused", sequence: refused };
  const unseen = event.metadata?.user_shell_unseen;
  return typeof unseen === "number" ? { kind: "unseen", sequence: unseen } : null;
}

// A note on a command, which its own card already says.
export function isShellNote(event: EventRecord): boolean {
  return noteOf(event) !== null;
}

// The notes on commands sent from Waypoint, by the sequence of the message each
// is about. A note is a system note, which a transcript that leaves notes out
// still needs to read.
export function shellNotes(events: EventRecord[]): Map<number, ShellNote> {
  const notes = new Map<number, ShellNote>();
  for (const event of events) {
    const note = noteOf(event);
    if (!note) continue;
    const reason = event.text.replace(/^Command (?:not run|sent):\s*/, "");
    notes.set(note.sequence, { kind: note.kind, reason: reason.charAt(0).toUpperCase() + reason.slice(1) });
  }
  return notes;
}

// The command a message `!command` stands for, else null. A message with
// attachments is a message, not a command.
export function bangCommand(event: EventRecord): string | null {
  if (event.kind !== "user_input" || !event.text.startsWith("!")) return null;
  const attachments = event.metadata?.attachments;
  if (Array.isArray(attachments) && attachments.length > 0) return null;
  return commandKey(event.text.slice(1)) || null;
}

// What two spellings of one command share: the typed text, trimmed and with its
// line breaks as the agent records them.
function commandKey(command: string): string {
  return command.replace(/\r\n/g, "\n").trim();
}

// The command a call records.
function userShellCommand(pair: ToolPair): string {
  const command = asRecord(pair.call?.metadata?.tool_input)?.command;
  return typeof command === "string" ? commandKey(command) : "";
}

// A result ends its command when it says so. The pieces of output that stream
// before it say nothing.
function ended(result: EventRecord | null): boolean {
  return result?.metadata?.ended === true;
}

function exitCodeOf(result: EventRecord | null): number | null {
  const code = result?.metadata?.exit_code;
  return typeof code === "number" ? code : null;
}

function durationOf(call: EventRecord | null, result: EventRecord | null): number | null {
  const recorded = result?.metadata?.duration_ms;
  if (typeof recorded === "number") return recorded;
  if (!call || !result || !ended(result)) return null;
  const span = Date.parse(result.ts) - Date.parse(call.ts);
  return Number.isFinite(span) && span >= 0 ? span : null;
}

export function userShellView(pair: ToolPair, live: boolean, sender: ShellSender | null = null): UserShellView {
  const { call, result } = pair;
  let state: UserShellState;
  if (!ended(result)) state = live ? "running" : "ended";
  else if (result?.metadata?.is_error === true) state = "failed";
  else if (result?.metadata?.is_error === false) state = "done";
  else state = "finished";
  return {
    command: userShellCommand(pair),
    sender: senderLabel(sender),
    output: result?.text ?? "",
    state,
    reason: null,
    exitCode: exitCodeOf(result),
    durationMs: durationOf(call, result),
  };
}

// A command sent from Waypoint that the agent's stream has not shown yet.
export function sentShellView(event: EventRecord, note: ShellNote | null, live: boolean): UserShellView {
  let state: UserShellState;
  if (note) state = note.kind === "refused" ? "not_run" : "sent";
  else state = live ? "waiting" : "ended";
  return {
    command: bangCommand(event) ?? "",
    sender: senderLabel(shellSender(event)),
    output: "",
    state,
    reason: note?.reason || null,
    exitCode: null,
    durationMs: null,
  };
}

// A command sent from Waypoint that the agent's stream has not shown: what the
// server noted of it, where it did.
export interface SentShell {
  note: ShellNote | null;
}

// A command the human sends from Waypoint is recorded as a `!command` message
// before the agent runs it, and a plain `!command` message may run as one on a
// Claude terminal. Each such message gives way to the first later call of its
// command that no earlier message claimed, a message sent from Waypoint before a
// plain one (a plain one may be only text for the model), so the command shows
// once, as that call's card. A message sent from Waypoint that is not claimed
// stands for its command, waiting for the agent.
export function foldShellMessages(items: LeafItem[], notes: Map<number, ShellNote>): LeafItem[] {
  const unclaimed = new Map<string, { sent: number[]; plain: number[] }>();
  const claimed = new Set<number>();
  // The sender of the message each pair took over, by the pair's index.
  const senders = new Map<number, ShellSender>();
  items.forEach((item, index) => {
    if (item.kind === "single") {
      if (notes.has(item.event.sequence)) return;
      const command = bangCommand(item.event);
      if (command === null) return;
      let waiting = unclaimed.get(command);
      if (!waiting) {
        waiting = { sent: [], plain: [] };
        unclaimed.set(command, waiting);
      }
      (isSentShell(item.event) ? waiting.sent : waiting.plain).push(index);
    } else if (isUserShellPair(item.pair)) {
      const waiting = unclaimed.get(userShellCommand(item.pair));
      const earlier = waiting?.sent.shift() ?? waiting?.plain.shift();
      if (earlier !== undefined) {
        claimed.add(earlier);
        const message = items[earlier];
        const sender = message.kind === "single" ? shellSender(message.event) : null;
        if (sender) senders.set(index, sender);
      }
    }
  });
  const folded: LeafItem[] = [];
  items.forEach((item, index) => {
    if (claimed.has(index)) return;
    if (item.kind === "single" && isSentShell(item.event)) {
      folded.push({ ...item, shell: { note: notes.get(item.event.sequence) ?? null } });
      return;
    }
    const sentBy = senders.get(index);
    folded.push(item.kind === "pair" && sentBy ? { ...item, sentBy } : item);
  });
  return folded;
}
