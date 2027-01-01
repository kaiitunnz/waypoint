import type { EventRecord } from "../types";

// The message a note says the agent never took, by its sequence: a note is the server's word that
// the record before it did not go through. Null where the note names none.
export function refusedMessage(note: Pick<EventRecord, "metadata">): number | null {
  const named = note.metadata?.not_delivered ?? note.metadata?.user_shell_refused;
  return typeof named === "number" ? named : null;
}
