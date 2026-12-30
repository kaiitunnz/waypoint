import { draftKey, type DraftStore } from "./draftStore";
import { liveDraft } from "./liveDrafts";

// The name a field's text is kept under: the one it was given, else its session's.
export function draftNameFor(draftName: string | null, sessionId: string): string {
  return draftName ?? sessionId;
}

// The text a field opens with. Text an agent handed back while no field was open is stored under the
// session, so a field that keeps its text under another name takes it over.
export function openingDraft(store: DraftStore, host: string, sessionId: string, storeKey: string): string {
  if (storeKey !== sessionId) {
    const returned = store.readReturned(host, sessionId);
    if (returned && store.restore(host, storeKey, returned, true)) store.clearReturned(host, sessionId);
  }
  return liveDraft(draftKey(host, storeKey)) ?? store.read(host, storeKey);
}
