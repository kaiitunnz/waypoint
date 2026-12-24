// Text an agent hands back unsent goes into the session's message box on the device that answered,
// only where that box and its stored draft are empty.

import { draftKey, draftStore, type DraftStore } from "./draftStore";

// A composer's field setter.
type Take = (update: (current: string) => string) => void;

// The mounted composers, by draft key.
const open = new Map<string, Set<Take>>();

export function openComposer(host: string, sessionId: string, take: Take): () => void {
  const key = draftKey(host, sessionId);
  const takers = open.get(key) ?? new Set<Take>();
  open.set(key, takers.add(take));
  return () => {
    takers.delete(take);
    if (takers.size === 0) open.delete(key);
  };
}

export function offerReturnedInput(host: string, sessionId: string, text: string, store: DraftStore = draftStore): void {
  const takers = open.get(draftKey(host, sessionId));
  if (takers) for (const take of takers) take((current) => current || text);
  // Stored for the composer that next opens here.
  else store.restore(host, sessionId, text, true);
}

export async function keepReturnedInput(host: string, sessionId: string, answered: Promise<string | null>): Promise<void> {
  const text = await answered;
  if (text) offerReturnedInput(host, sessionId, text);
}
