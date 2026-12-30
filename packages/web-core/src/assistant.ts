// The Personal Assistant's rules that both apps share: its threads, the session list's view of which
// session it is, and what its settings can offer.
import { humaniseBackend, transportLabel, type BackendCatalog } from "./backends";
import { CLEAR_ACTION, RECONNECT_ACTION } from "./session/inspectorActions";
import { isExitedSession } from "./session/send";
import type {
  AssistantAttachRequest,
  AssistantResetRequest,
  AssistantSettingsSource,
  AssistantSummary,
  AssistantThreadOption,
  Backend,
  BackendDescriptor,
  EventRecord,
  SessionRecord,
  SessionStatus,
} from "./types";

export const ASSISTANT_MARK = "⁂";

// The prompts an empty conversation offers; each is sent as it is.
export const ASSISTANT_STARTER_PROMPTS: readonly string[] = [
  "List my Waypoint sessions and their status",
  "What's using CPU and memory on this host right now?",
  "Summarize what my running agents are working on",
  "Which sessions are idle or exited?",
];

// Thread summaries differ per backend: claude and codex send ISO datetimes, opencode epoch
// milliseconds (or seconds). "" where there is no usable timestamp.
export function threadTimestamp(value: string | number | null | undefined): string {
  if (typeof value === "number" && Number.isFinite(value)) {
    return new Date(value < 1e12 ? value * 1000 : value).toISOString();
  }
  return typeof value === "string" ? value : "";
}

export interface BackendThreadSummary {
  id: string;
  title?: string | null;
  updated_at?: string | number | null;
  preview?: string | null;
}

export function assistantThreadOption(thread: BackendThreadSummary): AssistantThreadOption {
  return {
    id: thread.id,
    title: thread.title || thread.id,
    updatedAt: threadTimestamp(thread.updated_at),
    preview: thread.preview ?? null,
  };
}

// The sessions a list marks as the assistant. A replacement can show the old and the new one for a
// moment, or only the new one.
export function assistantRowIds(sessions: readonly Pick<SessionRecord, "id" | "source">[]): string[] {
  return sessions.filter((session) => session.source === "assistant").map((session) => session.id);
}

// Whether a list disagrees with the session known to be the assistant, so it is worth reading again.
export function assistantMoved(current: string | null, rows: readonly string[]): boolean {
  if (current === null) return rows.length > 0;
  return !rows.includes(current) || rows.some((id) => id !== current);
}

// The starter prompts show while nothing has been said to an assistant that can take one. The
// agent's own launch notes are not conversation.
export function offersStarterPrompts(
  session: Pick<SessionRecord, "status"> | null,
  thread: { loaded: boolean; events: readonly EventRecord[]; hasOlder: boolean; pending: number },
): boolean {
  if (!thread.loaded || thread.hasOlder || thread.pending > 0 || isExitedSession(session)) return false;
  return !thread.events.some((event) => event.kind === "user_input" || event.kind === "agent_output" || event.kind === "tool_call");
}

// A thread can be resumed where the agent can list its threads and import one.
export function canResumeAssistantThread(backends: readonly BackendDescriptor[], backend: Backend): boolean {
  const capabilities = backends.find((descriptor) => descriptor.id === backend)?.capabilities;
  return Boolean(capabilities?.supports_thread_discovery && capabilities.supports_thread_import);
}

// The calls the settings form makes.
export interface AssistantThreadCalls {
  reset: (request?: AssistantResetRequest) => Promise<AssistantSummary | null>;
  attach: (request: AssistantAttachRequest) => Promise<AssistantSummary | null>;
  listThreads: (backend: Backend, accountProfileId: string | null) => Promise<AssistantThreadOption[]>;
}

// The assistant's side of the settings form.
export function assistantSettingsSource(
  actions: AssistantThreadCalls,
  backends: BackendDescriptor[],
  catalog: BackendCatalog,
): AssistantSettingsSource {
  return {
    backends,
    accountProfilesFor: (backend) => catalog.accountProfilesFor(backend),
    onSwitchBackend: async (backend, transport, accountProfileId, usage) => {
      await actions.reset({ backend, transport, account_profile_id: accountProfileId, ...usage });
    },
    onAttachThread: async (backend, threadId, accountProfileId, usage) => {
      await actions.attach({ backend, thread_id: threadId, account_profile_id: accountProfileId, ...usage });
    },
    listThreads: actions.listThreads,
  };
}

// What a confirmation asks, before an action that stops, revives or replaces the conversation.
export interface AssistantQuestion {
  title: string;
  detail: string;
  confirmLabel: string;
  tone: "danger" | "primary";
}

const LIFECYCLE = ["clear", "terminate", "reconnect"] as const;

export type AssistantAction = (typeof LIFECYCLE)[number];

// Whether a screen's action is one the assistant takes through its own calls, asking first.
export function isAssistantAction(id: string): id is AssistantAction {
  return (LIFECYCLE as readonly string[]).includes(id);
}

export const ASSISTANT_KEPT = "The current conversation is kept as an exited session.";

export function lifecycleQuestion(action: AssistantAction, supportsReattach: boolean): AssistantQuestion {
  switch (action) {
    case "clear":
      return { title: "Clear context?", detail: `This starts a new conversation. ${ASSISTANT_KEPT}`, confirmLabel: "Clear context", tone: "primary" };
    case "terminate":
      return {
        title: "Terminate the assistant?",
        detail: supportsReattach ? "You can reconnect later to resume this conversation." : "Clear context then starts a new conversation.",
        confirmLabel: "Terminate",
        tone: "danger",
      };
    case "reconnect":
      return { title: "Reconnect the assistant?", detail: "This resumes the conversation.", confirmLabel: "Reconnect", tone: "primary" };
  }
}

export function replacementQuestion(
  replacement: { backend: Backend; transport: string; threadId: string | null },
  catalog?: BackendCatalog,
): AssistantQuestion {
  if (replacement.threadId) return { title: "Resume this thread?", detail: ASSISTANT_KEPT, confirmLabel: "Resume", tone: "primary" };
  const to = `${humaniseBackend(replacement.backend, catalog)}, ${transportLabel(replacement.transport, catalog) ?? replacement.transport}`;
  return { title: `Switch to ${to}?`, detail: `This starts a new conversation. ${ASSISTANT_KEPT}`, confirmLabel: "Switch", tone: "primary" };
}

// The line above the composer while the assistant is not running, with the one action that brings a
// conversation back.
export function assistantStrip(status: SessionStatus, supportsReattach: boolean): { label: string; action: typeof CLEAR_ACTION | typeof RECONNECT_ACTION } | null {
  if (!isExitedSession({ status })) return null;
  return { label: status === "error" ? "Assistant in error" : "Assistant exited", action: supportsReattach ? RECONNECT_ACTION : CLEAR_ACTION };
}
