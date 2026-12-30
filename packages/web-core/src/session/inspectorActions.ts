import type { SessionRecord } from "../types";
import { isExitedSession } from "./send";

export type InspectorActionId =
  | "switch"
  | "new"
  | "fork"
  | "terminal"
  | "chat"
  | "files"
  | "workspace"
  | "settings"
  | "rename"
  | "pin"
  | "unpin"
  | "refresh"
  | "reconnect"
  | "clear"
  | "terminate"
  | "delete";

export interface InspectorAction {
  id: InspectorActionId;
  label: string;
  tone?: "danger";
}

// The actions a session menu can hold, besides the screen's own.
export type MenuActionId = Extract<InspectorActionId, "pin" | "unpin" | "rename" | "settings" | "fork" | "clear" | "terminate" | "delete">;

export interface MenuAction extends InspectorAction {
  id: MenuActionId;
}

export interface InspectorActionOptions {
  surface: "pane" | "sheet";
  session: Pick<SessionRecord, "status" | "pinned_at">;
  // The session mirrors its terminal, so the Chat/Terminal switch is offered.
  hasPane: boolean;
  terminalOnly: boolean;
  view: "chat" | "terminal";
  dormant: boolean;
  hasFiles: boolean;
  canFork: boolean;
  // Present on the assistant's screen, which cannot rename, pin or delete its session.
  assistant?: AssistantRules;
}

export interface AssistantRules {
  // A stopped thread can be revived.
  supportsReattach: boolean;
}

export interface InspectorFoot {
  reconnect: InspectorAction | null;
  // The assistant's Clear context.
  clear: MenuAction | null;
  // Terminate or Delete; an exited assistant has neither.
  end: MenuAction | null;
}

export interface InspectorActions {
  // The sheet's tiles, the end action last. The pane has none: Settings is its tab and Schedule is
  // the composer's.
  tiles: InspectorAction[];
  foot: InspectorFoot | null;
}

export const CLEAR_ACTION = { id: "clear", label: "Clear context" } as const satisfies MenuAction;
export const RECONNECT_ACTION = { id: "reconnect", label: "Reconnect" } as const satisfies InspectorAction;
const TERMINATE: MenuAction = { id: "terminate", label: "Terminate", tone: "danger" };
const DELETE: MenuAction = { id: "delete", label: "Delete", tone: "danger" };

// Whether a stopped conversation can be brought back by hand. A session that restarts on the next
// send (`dormant`) can; the assistant's thread can wherever its agent revives one.
export function canReconnect(session: Pick<SessionRecord, "status">, dormant: boolean, assistant?: AssistantRules): boolean {
  return assistant ? isExitedSession(session) && assistant.supportsReattach : dormant;
}

// Stopping, reviving and replacing the session. The assistant's thread is revived only where its
// agent can, is never deleted, and can always be replaced.
function lifecycle(session: Pick<SessionRecord, "status">, dormant: boolean, assistant: AssistantRules | undefined): InspectorFoot {
  const reconnect = canReconnect(session, dormant, assistant) ? RECONNECT_ACTION : null;
  const exited = session.status === "exited";
  if (!assistant) return { reconnect, clear: null, end: exited ? DELETE : TERMINATE };
  return { reconnect, clear: CLEAR_ACTION, end: exited ? null : TERMINATE };
}

// Whether the assistant's screen still offers a lifecycle action: a question asked about one it no longer
// offers has nothing left to do.
export function assistantOffers(action: InspectorActionId, session: Pick<SessionRecord, "status">, assistant: AssistantRules): boolean {
  const { reconnect, clear, end } = lifecycle(session, false, assistant);
  return [reconnect, clear, end].some((offered) => offered?.id === action);
}

const present = <Action extends InspectorAction>(actions: (Action | null)[]): Action[] => actions.filter((action): action is Action => action !== null);

export function inspectorActions(options: InspectorActionOptions): InspectorActions {
  const { surface, session, hasPane, terminalOnly, view, dormant, hasFiles, canFork, assistant } = options;
  const foot = lifecycle(session, dormant, assistant);
  if (surface === "pane") return { tiles: [], foot };
  const tiles: (InspectorAction | null)[] = [
    { id: "switch", label: "Switch" },
    { id: "new", label: "New session" },
    canFork ? { id: "fork", label: "Fork" } : null,
    hasPane && !terminalOnly ? (view === "terminal" ? { id: "chat", label: "Chat" } : { id: "terminal", label: "Terminal" }) : null,
    hasFiles ? { id: "files", label: "Files" } : null,
    { id: "workspace", label: "Workspace" },
    { id: "settings", label: "Settings" },
    assistant ? null : { id: "rename", label: "Rename" },
    assistant ? null : session.pinned_at ? { id: "unpin", label: "Unpin" } : { id: "pin", label: "Pin" },
    { id: "refresh", label: "Refresh" },
    foot.reconnect,
    foot.clear,
    foot.end,
  ];
  return { tiles: present(tiles), foot: null };
}

// The ⋯ menu around the screen's own actions (refresh, reconnect): what leads it and what ends it.
export function sessionMenuActions(
  session: Pick<SessionRecord, "status" | "pinned_at">,
  canFork: boolean,
  assistant?: AssistantRules,
): { lead: MenuAction[]; tail: MenuAction[] } {
  const settings: MenuAction = { id: "settings", label: "Settings…" };
  const pin: MenuAction = session.pinned_at ? { id: "unpin", label: "Unpin" } : { id: "pin", label: "Pin" };
  const fork: MenuAction | null = canFork ? { id: "fork", label: "Fork…" } : null;
  const { clear, end } = lifecycle(session, false, assistant);
  return { lead: assistant ? [settings] : present([pin, { id: "rename", label: "Rename" }, settings, fork]), tail: present([clear, end]) };
}
