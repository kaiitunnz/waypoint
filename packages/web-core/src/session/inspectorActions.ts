import type { SessionRecord } from "../types";

export type InspectorActionId =
  | "switch"
  | "new"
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
export type MenuActionId = Extract<InspectorActionId, "pin" | "unpin" | "rename" | "settings" | "clear" | "terminate" | "delete">;

export interface MenuAction extends InspectorAction {
  id: MenuActionId;
}

export function sessionEndAction(session: Pick<SessionRecord, "status">): "terminate" | "delete" {
  return session.status === "exited" ? "delete" : "terminate";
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
  clear?: MenuAction;
  // Terminate or Delete; the stopped assistant has neither.
  end: MenuAction | null;
}

export interface InspectorActions {
  // The sheet's tiles, the end action last. The pane has none: Settings is its tab and Schedule is
  // the composer's.
  tiles: InspectorAction[];
  foot: InspectorFoot | null;
}

const CLEAR: MenuAction = { id: "clear", label: "Clear context" };
const RECONNECT: InspectorAction = { id: "reconnect", label: "Reconnect" };
const TERMINATE: MenuAction = { id: "terminate", label: "Terminate", tone: "danger" };
const DELETE: MenuAction = { id: "delete", label: "Delete", tone: "danger" };

// Stopping, reviving and replacing the session. The assistant's thread is revived only where its
// agent can, is never deleted, and can always be replaced.
function lifecycle(session: Pick<SessionRecord, "status">, dormant: boolean, assistant: AssistantRules | undefined): InspectorFoot {
  if (!assistant) {
    return { reconnect: dormant ? RECONNECT : null, end: sessionEndAction(session) === "delete" ? DELETE : TERMINATE };
  }
  const stopped = session.status === "exited" || session.status === "error";
  return {
    reconnect: stopped && assistant.supportsReattach ? RECONNECT : null,
    clear: CLEAR,
    end: session.status === "exited" ? null : TERMINATE,
  };
}

const present = <Action extends InspectorAction>(actions: (Action | null)[]): Action[] => actions.filter((action): action is Action => action !== null);

export function inspectorActions(options: InspectorActionOptions): InspectorActions {
  const { surface, session, hasPane, terminalOnly, view, dormant, hasFiles, assistant } = options;
  const foot = lifecycle(session, dormant, assistant);
  if (surface === "pane") return { tiles: [], foot };
  const tiles: (InspectorAction | null)[] = [
    { id: "switch", label: "Switch" },
    { id: "new", label: "New session" },
    hasPane && !terminalOnly ? (view === "terminal" ? { id: "chat", label: "Chat" } : { id: "terminal", label: "Terminal" }) : null,
    hasFiles ? { id: "files", label: "Files" } : null,
    { id: "workspace", label: "Workspace" },
    { id: "settings", label: "Settings" },
    assistant ? null : { id: "rename", label: "Rename" },
    assistant ? null : session.pinned_at ? { id: "unpin", label: "Unpin" } : { id: "pin", label: "Pin" },
    { id: "refresh", label: "Refresh" },
    foot.reconnect,
    foot.clear ?? null,
    foot.end,
  ];
  return { tiles: present(tiles), foot: null };
}

// The ⋯ menu around the screen's own actions (refresh, reconnect): what leads it and what ends it.
export function sessionMenuActions(
  session: Pick<SessionRecord, "status" | "pinned_at">,
  assistant?: AssistantRules,
): { lead: MenuAction[]; tail: MenuAction[] } {
  const settings: MenuAction = { id: "settings", label: "Settings…" };
  const pin: MenuAction = session.pinned_at ? { id: "unpin", label: "Unpin" } : { id: "pin", label: "Pin" };
  const { clear, end } = lifecycle(session, false, assistant);
  return { lead: assistant ? [settings] : [pin, { id: "rename", label: "Rename" }, settings], tail: present([clear ?? null, end]) };
}
