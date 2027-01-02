"use client";

import { useCallback, useEffect, useState, type ReactNode } from "react";

import type { SessionRecord } from "@waypoint/web-core/types";

import { ServerScope } from "@/components/shell/ServerScope";
import { useShellData } from "@/lib/shell-data";

import { SessionDialogs, type HomeDialog } from "./SessionDialogs";
import { SessionMenu } from "./SessionMenu";
import { useConfirmedActions, useScopedSessionActions } from "./useSessionMenuActions";

export type OpenDialog = (server: string, dialog: HomeDialog) => void;

interface ListDialogsOptions {
  // Runs after a session is deleted from a dialog.
  onRemoved?: (server: string, sessionId: string) => void;
  // Receives the session record after a rename or a pin change.
  onUpdated?: (server: string, session: SessionRecord) => void;
}

// The dialogs of a list over several servers. One is on the server it was opened for, and stays with
// it wherever its row moves.
export function useListDialogs(options: ListDialogsOptions = {}): { openDialog: OpenDialog; dialogs: ReactNode } {
  const [open, setOpen] = useState<{ server: string; dialog: HomeDialog } | null>(null);
  const openDialog = useCallback<OpenDialog>((server, dialog) => setOpen({ server, dialog }), []);
  const close = useCallback(() => setOpen(null), []);
  return {
    openDialog,
    dialogs: open ? (
      <ServerScope server={open.server} fallback={null}>
        <ListDialog key={`${open.server} ${open.dialog.kind}`} dialog={open.dialog} onClose={close} {...options} />
      </ServerScope>
    ) : null,
  };
}

function ListDialog({ dialog, onClose, onRemoved, onUpdated }: ListDialogsOptions & { dialog: HomeDialog; onClose: () => void }) {
  const { key, standing } = useShellData();
  const actions = useScopedSessionActions();
  const removed = useCallback((sessionId: string) => onRemoved?.(key, sessionId), [onRemoved, key]);
  const updated = useCallback((session: SessionRecord) => onUpdated?.(key, session), [onUpdated, key]);
  const confirmed = useConfirmedActions(actions, { onRemoved: removed, onUpdated: updated });
  // Nothing typed for a server that signed this device out goes anywhere.
  useEffect(() => {
    if (standing === "signed-out") onClose();
  }, [standing, onClose]);
  return <SessionDialogs dialog={dialog} actions={confirmed} onClose={onClose} />;
}

interface ListSessionMenuProps {
  session: SessionRecord;
  subtitle: string;
  openDialog: OpenDialog;
  onUpdated?: (server: string, session: SessionRecord) => void;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}

// A row's menu in such a list, drawn in the row's server scope: a pin acts at once, the rest open
// their dialog.
export function ListSessionMenu({ session, subtitle, openDialog, onUpdated, open, onOpenChange }: ListSessionMenuProps) {
  const { key } = useShellData();
  const actions = useScopedSessionActions();
  return (
    <SessionMenu
      session={session}
      subtitle={subtitle}
      open={open}
      onOpenChange={onOpenChange}
      onAction={(action, target) => {
        if (action === "pin" || action === "unpin") {
          void actions.setPinned(target.id, action === "pin", (updated) => onUpdated?.(key, updated));
        } else {
          openDialog(key, { kind: action, session: target });
        }
      }}
    />
  );
}
