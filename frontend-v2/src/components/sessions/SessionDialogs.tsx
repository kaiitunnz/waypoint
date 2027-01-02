"use client";

import type { SessionActions } from "@waypoint/web-core/hooks/useSessionActions";
import type { AssistantSettingsSource, SessionRecord } from "@waypoint/web-core/types";

import { ForkDialog } from "@/components/session/fork/ForkDialog";
import { SessionSettingsDialog } from "@/components/session/settings/SessionSettingsDialog";
import { useShowsServer } from "@/components/shell/ShowsServer";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { useShellData } from "@/lib/shell-data";

import { RenameDialog } from "./RenameDialog";

export type HomeDialog =
  | { kind: "rename"; session: SessionRecord }
  | { kind: "settings"; session: SessionRecord }
  | { kind: "fork"; session: SessionRecord }
  | { kind: "terminate"; session: SessionRecord }
  | { kind: "delete"; session: SessionRecord }
  | { kind: "deleteExited" };

// `server` names the one the dialog is on, where that needs saying.
function confirmation(dialog: Exclude<HomeDialog, { kind: "rename" | "settings" | "fork" }>, actions: SessionActions, server: string | null) {
  switch (dialog.kind) {
    case "terminate":
      return {
        title: "Terminate session",
        detail: "Any running command will be stopped.",
        confirmLabel: "Terminate",
        failureTitle: "Couldn't terminate the session",
        run: () => actions.terminate(dialog.session.id),
      };
    case "delete":
      return {
        title: "Delete session",
        detail: "The session and its transcript are deleted. This cannot be undone.",
        confirmLabel: "Delete",
        failureTitle: "Couldn't delete the session",
        run: () => actions.remove(dialog.session.id),
      };
    case "deleteExited":
      return {
        title: server === null ? "Delete exited sessions" : `Delete exited sessions on ${server}`,
        detail: "Every exited session and its transcript is deleted. This cannot be undone.",
        confirmLabel: "Delete exited",
        failureTitle: "Couldn't delete the exited sessions",
        run: () => actions.removeExited(),
      };
  }
}

interface SessionDialogsProps {
  dialog: HomeDialog | null;
  actions: SessionActions;
  onClose: () => void;
  // The assistant's side of the settings form, on its screen.
  assistant?: AssistantSettingsSource;
}

export function SessionDialogs({ dialog, actions, onClose, assistant }: SessionDialogsProps) {
  const { saved } = useShellData();
  const shows = useShowsServer();
  if (!dialog) return null;
  if (dialog.kind === "rename") {
    return (
      <RenameDialog
        session={dialog.session}
        onSave={(title) => void actions.rename(dialog.session, title)}
        onClose={onClose}
      />
    );
  }
  if (dialog.kind === "fork") {
    return <ForkDialog session={dialog.session} onClose={onClose} />;
  }
  if (dialog.kind === "settings") {
    return <SessionSettingsDialog session={dialog.session} assistant={assistant} onApplied={actions.recordUpdate} onClose={onClose} />;
  }
  const { run, ...text } = confirmation(dialog, actions, shows ? saved.name : null);
  return <ConfirmDialog open {...text} onConfirm={run} onClose={onClose} />;
}
