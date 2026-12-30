import type { SessionRecord } from "../types";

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
  | "terminate"
  | "delete";

export interface InspectorAction {
  id: InspectorActionId;
  label: string;
  tone?: "danger";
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
  canFork: boolean;
}

export interface InspectorFoot {
  reconnect: InspectorAction | null;
  end: InspectorAction;
}

export interface InspectorActions {
  // The sheet's tiles, the end action last. The pane has none: Settings is its tab and Schedule is
  // the composer's.
  tiles: InspectorAction[];
  foot: InspectorFoot | null;
}

export function inspectorActions(options: InspectorActionOptions): InspectorActions {
  const { surface, session, hasPane, terminalOnly, view, dormant, hasFiles, canFork } = options;
  const reconnect: InspectorAction | null = dormant ? { id: "reconnect", label: "Reconnect" } : null;
  const end: InspectorAction =
    sessionEndAction(session) === "delete"
      ? { id: "delete", label: "Delete", tone: "danger" }
      : { id: "terminate", label: "Terminate", tone: "danger" };
  if (surface === "pane") return { tiles: [], foot: { reconnect, end } };
  const tiles: (InspectorAction | null)[] = [
    { id: "switch", label: "Switch" },
    { id: "new", label: "New session" },
    canFork ? { id: "fork", label: "Fork" } : null,
    hasPane && !terminalOnly ? (view === "terminal" ? { id: "chat", label: "Chat" } : { id: "terminal", label: "Terminal" }) : null,
    hasFiles ? { id: "files", label: "Files" } : null,
    { id: "workspace", label: "Workspace" },
    { id: "settings", label: "Settings" },
    { id: "rename", label: "Rename" },
    session.pinned_at ? { id: "unpin", label: "Unpin" } : { id: "pin", label: "Pin" },
    { id: "refresh", label: "Refresh" },
    reconnect,
    end,
  ];
  return { tiles: tiles.filter((action): action is InspectorAction => action !== null), foot: null };
}
