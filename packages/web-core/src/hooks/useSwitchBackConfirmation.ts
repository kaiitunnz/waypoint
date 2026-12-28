"use client";

import type { BackendCatalog } from "../backends";
import { offersSwitchBack, questionAsItStands, type SwitchBackQuestion } from "../session/modelFallback";
import type { SessionRecord } from "../types";
import { useConfirmation } from "./useConfirmation";

// A switch back's question as a dialog holds it: open until answered, worded for the session as it
// is now, and declined once no switch back is offered.
export function useSwitchBackConfirmation(session: SessionRecord | null, catalog: BackendCatalog) {
  const { question, ask, answer } = useConfirmation<SwitchBackQuestion>(!offersSwitchBack(session, catalog));
  return { question: questionAsItStands(question, session, catalog), ask, answer };
}
