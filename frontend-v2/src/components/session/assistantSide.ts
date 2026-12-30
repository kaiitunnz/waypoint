import type { ComposerHandoff } from "@waypoint/web-core/session/composerHandoff";
import type { AssistantRules } from "@waypoint/web-core/session/inspectorActions";
import type { AssistantSettingsSource } from "@waypoint/web-core/types";

// What only the assistant's page knows of its session, and how it is stopped, revived and replaced.
export interface AssistantSide extends AssistantRules {
  // The id the agent's own CLI resumes this thread by.
  threadId: string | null;
  settings: AssistantSettingsSource;
  // What the message box hands to the one that replaces it.
  composer: ComposerHandoff;
  reset: () => Promise<unknown>;
  terminate: () => Promise<unknown>;
  reattach: () => Promise<unknown>;
}
