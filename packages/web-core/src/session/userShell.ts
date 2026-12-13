import { readToolName } from "../events";
import type { EventRecord, SessionStatus } from "../types";
import type { ToolPair } from "./transcript";

// The tool name of a command the human ran in a session: the agent's own call
// and result of it, which every agent records alike.
export const USER_SHELL_TOOL = "UserShell";

// A command that has not ended is `waiting` (sent, not yet run by the agent) or
// `running`. It ends `done` or `failed` once its result says so, `not_run` where
// the server refused it, and `ended` where its session exited before it did.
export type UserShellState = "waiting" | "running" | "done" | "failed" | "not_run" | "ended";

export interface UserShellView {
  command: string;
  output: string;
  state: UserShellState;
  // Why the server refused it, for a command that did not run.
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

// The `!command` message the shell action records when the human runs a command
// from Waypoint.
export function isSentShell(event: EventRecord): boolean {
  return event.kind === "user_input" && event.metadata?.user_shell === true;
}

// The messages the server refused to run as commands, by sequence, with its
// reason: each is told by a note, which a transcript that leaves notes out still
// needs to read.
export function shellRefusals(events: EventRecord[]): Map<number, string> {
  const refusals = new Map<number, string>();
  for (const event of events) {
    const sequence = event.metadata?.user_shell_refused;
    if (typeof sequence !== "number") continue;
    const reason = event.text.replace(/^Command not run:\s*/, "");
    refusals.set(sequence, reason.charAt(0).toUpperCase() + reason.slice(1));
  }
  return refusals;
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

// A result ends its command when it says whether the command failed. The pieces
// of output that stream before it say nothing.
function ended(result: EventRecord | null): boolean {
  return typeof result?.metadata?.is_error === "boolean";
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

// A session whose agent is gone runs no command.
export function sessionRunsCommands(status: SessionStatus | undefined): boolean {
  return status !== "exited" && status !== "error";
}

export function userShellView(pair: ToolPair, live: boolean): UserShellView {
  const { call, result } = pair;
  let state: UserShellState;
  if (ended(result)) state = result?.metadata?.is_error === true ? "failed" : "done";
  else state = live ? "running" : "ended";
  return {
    command: userShellCommand(pair),
    output: result?.text ?? "",
    state,
    reason: null,
    exitCode: exitCodeOf(result),
    durationMs: durationOf(call, result),
  };
}

// A command sent from Waypoint that the agent's stream has not shown yet.
export function sentShellView(event: EventRecord, refusal: string | null, live: boolean): UserShellView {
  return {
    command: commandKey(event.text.slice(1)),
    output: "",
    state: refusal !== null ? "not_run" : live ? "waiting" : "ended",
    reason: refusal || null,
    exitCode: null,
    durationMs: null,
  };
}
