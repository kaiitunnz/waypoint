// What a person reads when a request fails, and what kind of failure it was.

import {
  ApiError,
  CWD_NOT_FOUND_DETAIL,
  type LinkRefusalCode,
  type RefusalCode,
  RESTART_REQUIRED_DETAIL,
  SSH_MASTER_REQUIRED_DETAIL,
} from "./api";

export const OFFLINE_MESSAGE = "Couldn't reach Waypoint.";

export const NOT_READY_MESSAGE = "The agent isn't ready for a reply yet. Try again in a moment.";

// A reply sent right after a question appears can hit a session that is still
// opening its dialog: 409 "the session is waiting on a dialog" or "the agent is
// not ready for a reply". Other conflicts (a session that is not running, an
// operation already in progress) are real answers and are not retried.
const NOT_READY_DETAIL = /not ready|waiting on a dialog/i;

export function isAgentNotReady(error: unknown): boolean {
  return error instanceof ApiError && error.status === 409 && NOT_READY_DETAIL.test(error.message);
}

const CODE_SENTENCES: Record<Exclude<RefusalCode, LinkRefusalCode>, string> = {
  "ssh-master-required": "Connect to the SSH host first.",
  "request-closed": "The agent no longer waits for this request.",
  "request-in-terminal": "This request can only be answered in the terminal.",
  "waiting-on-dialog": "The session is waiting for your answer.",
};

// The codes whose detail says what to do, so the server's own words are kept.
const TELLING: ReadonlySet<RefusalCode> = new Set(["request-in-terminal", "waiting-on-dialog"]);

// Token details, in words.
const DETAIL_SENTENCES: Record<string, string> = {
  [SSH_MASTER_REQUIRED_DETAIL]: CODE_SENTENCES["ssh-master-required"],
  [CWD_NOT_FOUND_DETAIL]: "Folder not found.",
  [RESTART_REQUIRED_DETAIL]: "This change restarts the session.",
};

// How each browser words a request that never reached the server, for an error that
// arrives as its message alone.
const CONNECTION_TEXT = /^(failed to fetch|load failed|networkerror when attempting to fetch resource\.?)$/i;
const TOKEN = /^[a-z0-9]+([-_][a-z0-9]+)+$/;

function sentence(text: string): string {
  const trimmed = text.trim();
  const capitalised = trimmed.charAt(0).toUpperCase() + trimmed.slice(1);
  return /[.!?…]["'”’)]?$/.test(capitalised) ? capitalised : `${capitalised}.`;
}

// One sentence for `error`, which may be the message alone; `fallback` says what
// was being done, for an error with no words of its own.
export function errorSentence(error: unknown, fallback: string): string {
  if (error instanceof TypeError) return OFFLINE_MESSAGE;
  if (error instanceof ApiError && error.code) {
    const detail = error.message.trim();
    if (TELLING.has(error.code) && detail && !TOKEN.test(detail)) return sentence(detail);
    return (CODE_SENTENCES as Partial<Record<RefusalCode, string>>)[error.code] ?? sentence(detail);
  }
  const text = typeof error === "string" ? error.trim() : error instanceof Error ? error.message.trim() : "";
  if (CONNECTION_TEXT.test(text)) return OFFLINE_MESSAGE;
  if (DETAIL_SENTENCES[text]) return DETAIL_SENTENCES[text];
  if (isAgentNotReady(error)) return NOT_READY_MESSAGE;
  if (!text || TOKEN.test(text)) return sentence(fallback);
  return sentence(text);
}

// A heading and its reason on one line, saying the heading once where there is no other reason.
export function titledSentence(title: string, detail: string): string {
  return detail === `${title}.` ? detail : `${title}. ${detail}`;
}

// How an action shared between the apps answers a failure.
export interface ActionOptions {
  // Rejects with the failure, for a caller that says it itself, such as its confirmation.
  throws?: boolean;
}

// `refused`: the server answered no, and the same request would be answered no again.
export type RefusalKind = RefusalCode | "refused";

// Why the server refused, or null where the request failed and may go through on another try.
export function refusalKind(error: unknown): RefusalKind | null {
  if (!(error instanceof ApiError)) return null;
  if (error.code) return error.code;
  if (error.message === SSH_MASTER_REQUIRED_DETAIL) return "ssh-master-required";
  if (isAgentNotReady(error)) return null;
  // What was in the way is on its way out.
  if (error.status === 409 && /in progress/i.test(error.message)) return null;
  if (error.status >= 500 || error.status === 408 || error.status === 429) return null;
  return "refused";
}

// Wraps a call that may need its SSH host connected first, as `withConnection` does.
export type Connected = <T>(run: () => Promise<T>) => Promise<T>;

// The person backed out of connecting the host, so what they asked for does not run.
export class ConnectCancelled extends Error {
  constructor() {
    super("connecting was cancelled");
    this.name = "ConnectCancelled";
  }
}

// Runs `run`; where the server refuses it for want of an SSH connection, connects the host and
// runs it again. `connect` gets the target the refusal names, if any, and resolves false where
// the person backs out.
export async function withConnection<T>(
  run: () => Promise<T>,
  connect: (targetId: string | null) => Promise<boolean>,
): Promise<T> {
  try {
    return await run();
  } catch (error) {
    if (refusalKind(error) !== "ssh-master-required") throw error;
    const targetId = error instanceof ApiError ? error.launchTargetId : null;
    if (!(await connect(targetId))) throw new ConnectCancelled();
    return run();
  }
}
