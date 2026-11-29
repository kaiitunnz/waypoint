import type { SessionRecord } from "../types";

export type InspectorActionId =
  | "switch"
  | "terminal"
  | "chat"
  | "files"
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
  // Destructive: ends the session or deletes its transcript.
  danger?: boolean;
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
}

export interface InspectorFoot {
  reconnect: InspectorAction | null;
  end: InspectorAction;
}

export interface InspectorActions {
  // The sheet's tiles, ending with Reconnect where it applies and then the end action. The pane
  // has none: Settings is its tab and Schedule is the composer's.
  main: InspectorAction[];
  // The pane's foot. The sheet has none, as its tiles carry both actions.
  foot: InspectorFoot | null;
}

export function inspectorActions(options: InspectorActionOptions): InspectorActions {
  const { surface, session, hasPane, terminalOnly, view, dormant, hasFiles } = options;
  const reconnect: InspectorAction | null = dormant ? { id: "reconnect", label: "Reconnect" } : null;
  const end: InspectorAction =
    sessionEndAction(session) === "delete"
      ? { id: "delete", label: "Delete transcript", danger: true }
      : { id: "terminate", label: "Terminate", danger: true };
  if (surface === "pane") return { main: [], foot: { reconnect, end } };
  const main: (InspectorAction | null)[] = [
    { id: "switch", label: "Switch" },
    hasPane && !terminalOnly ? (view === "terminal" ? { id: "chat", label: "Chat" } : { id: "terminal", label: "Terminal" }) : null,
    hasFiles ? { id: "files", label: "Files" } : null,
    { id: "settings", label: "Settings" },
    { id: "rename", label: "Rename" },
    session.pinned_at ? { id: "unpin", label: "Unpin" } : { id: "pin", label: "Pin" },
    { id: "refresh", label: "Refresh" },
    reconnect,
    end,
  ];
  return { main: main.filter((action): action is InspectorAction => action !== null), foot: null };
}
