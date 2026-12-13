import { readToolName } from "../events";
import type { EventRecord } from "../types";
import type { ToolPair } from "./transcript";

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

export function shellSender(event: EventRecord): ShellSender | null {
  const id = event.metadata?.sender_session_id;
  if (typeof id !== "string" || !id) return null;
  const title = event.metadata?.sender_title;
  return { id, title: typeof title === "string" && title ? title : null };
}

function senderLabel(sender: ShellSender | null): string | null {
  return sender ? (sender.title ?? sender.id) : null;
}

// The `!command` message the shell action records when the human runs a command
// from Waypoint.
export function isSentShell(event: EventRecord): boolean {
  return event.kind === "user_input" && event.metadata?.user_shell === true;
}

// What the server noted of a command sent from Waypoint that the agent's stream
// does not show: it `refused` it, or took it but `unseen` stays its output.
export interface ShellNote {
  kind: "refused" | "unseen";
  reason: string;
}

// The notes on commands sent from Waypoint, by the sequence of the message each
// is about. A note is a system note, which a transcript that leaves notes out
// still needs to read.
export function shellNotes(events: EventRecord[]): Map<number, ShellNote> {
  const notes = new Map<number, ShellNote>();
  for (const event of events) {
    const metadata = event.metadata;
    const refused = metadata?.user_shell_refused;
    const unseen = metadata?.user_shell_unseen;
    const kind = typeof refused === "number" ? "refused" : typeof unseen === "number" ? "unseen" : null;
    const sequence = kind === "refused" ? refused : unseen;
    if (kind === null || typeof sequence !== "number") continue;
    const reason = event.text.replace(/^Command (?:not run|sent):\s*/, "");
    notes.set(sequence, { kind, reason: reason.charAt(0).toUpperCase() + reason.slice(1) });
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
export function commandKey(command: string): string {
  return command.replace(/\r\n/g, "\n").trim();
}

function toolInputCommand(event: EventRecord | null): string | null {
  const input = event?.metadata?.tool_input;
  const command =
    input && typeof input === "object" ? (input as Record<string, unknown>).command : undefined;
  return typeof command === "string" ? command : null;
}

// The command a call records.
export function userShellCommand(pair: ToolPair): string {
  const recorded = toolInputCommand(pair.call);
  if (recorded !== null) return commandKey(recorded);
  return commandKey((pair.call?.text ?? "").replace(/^\$ /, ""));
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
    command: commandKey(event.text.slice(1)),
    sender: senderLabel(shellSender(event)),
    output: "",
    state,
    reason: note?.reason || null,
    exitCode: null,
    durationMs: null,
  };
}
