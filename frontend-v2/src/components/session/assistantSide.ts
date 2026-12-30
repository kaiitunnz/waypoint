import type { AssistantRules } from "@waypoint/web-core/session/inspectorActions";
import type { AssistantSettingsSource } from "@waypoint/web-core/types";

// The Personal Assistant's side of the session screen: what only its page knows of the session, and how it is stopped,
// revived and replaced. A screen without it is an ordinary session's.
export interface AssistantSide extends AssistantRules {
  // The id the agent's own CLI resumes this thread by.
  threadId: string | null;
  settings: AssistantSettingsSource;
  reset: () => Promise<unknown>;
  terminate: () => Promise<unknown>;
  reattach: () => Promise<unknown>;
}
