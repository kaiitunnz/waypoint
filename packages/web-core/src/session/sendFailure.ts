// What becomes of a message or `!` command that did not go through.

import { ApiError, isAuthError } from "../api";
import { ConnectCancelled } from "../errors";
import { FollowUpError } from "../sessionDelivery";

// A send the chat keeps hold of if it does not go out: an immediate one the server records as the
// person's message. A `/` command may be taken over by the agent's plugin, which records none.
export function isTrackedSend({ immediate, shell, command, text }: { immediate: boolean; shell: boolean; command: boolean; text: string }): boolean {
  return immediate && (shell || (!command && !text.startsWith("/")));
}

// No answer at all, so it may or may not have arrived.
export function sendUnanswered(error: unknown): boolean {
  return !(error instanceof ApiError || error instanceof FollowUpError || error instanceof ConnectCancelled);
}

// True where it stays in the chat, marked; else its text is the box's again.
export function keepsFailedSend(
  error: unknown,
  {
    tracked,
    away,
    mixed,
  }: {
    tracked: boolean;
    // The person has left the session, and its box with it.
    away: boolean;
    // The box now holds the other kind: a command and a message never share it.
    mixed: boolean;
  },
): boolean {
  if (!tracked || isAuthError(error)) return false;
  if (away) return true;
  return !(error instanceof ConnectCancelled) && (sendUnanswered(error) || mixed);
}
