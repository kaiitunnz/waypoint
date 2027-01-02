"use client";

import { useCallback, useMemo, useState, type ReactNode } from "react";

import { errorSentence } from "@waypoint/web-core/errors";
import { useSessionActions, type SessionActions } from "@waypoint/web-core/hooks/useSessionActions";
import type { AssistantSettingsSource, SessionRecord } from "@waypoint/web-core/types";

import { useErrorDialogs } from "@/components/errors/ErrorDialogs";
import { useToast } from "@/components/ui/Toast";
import { useSessionsData, useShellData } from "@/lib/shell-data";

import { SessionDialogs, type HomeDialog } from "./SessionDialogs";
import type { SessionAction } from "./SessionMenu";

interface SessionMenuActions {
  // A menu's choice: pinning acts at once, the rest open their dialog.
  onAction: (action: SessionAction, session: SessionRecord) => void;
  openDialog: (dialog: HomeDialog) => void;
  rename: (session: SessionRecord, title: string) => Promise<void>;
  reattach: (sessionId: string) => Promise<void>;
  recordUpdate: (session: SessionRecord) => void;
  // Render once, beside the menus.
  dialogs: ReactNode;
}

interface SessionMenuOptions {
  // Runs after a session is deleted from a dialog.
  onRemoved?: (sessionId: string) => void;
  // Receives the session record after a rename or a pin change.
  onUpdated?: (session: SessionRecord) => void;
  // The assistant's side of the settings form, on its screen.
  assistant?: AssistantSettingsSource;
}

// The session actions of the server in scope.
export function useScopedSessionActions(): SessionActions {
  const { host, token } = useShellData();
  const feed = useSessionsData();
  const { toast } = useToast();
  const reportError = useCallback((message: string) => toast({ message: errorSentence(message, "Something went wrong"), tone: "error" }), [toast]);
  const { connected } = useErrorDialogs();
  const reconnected = useCallback(<T,>(run: () => Promise<T>) => connected(run, { verb: "reconnect" }), [connected]);
  return useSessionActions(host, token, feed, reportError, reconnected);
}

// `actions`, telling the screen what they did to a session.
export function useConfirmedActions(actions: SessionActions, { onRemoved, onUpdated }: Pick<SessionMenuOptions, "onRemoved" | "onUpdated">): SessionActions {
  return useMemo(
    () => ({
      ...actions,
      setPinned: (sessionId: string, pinned: boolean) => actions.setPinned(sessionId, pinned, onUpdated),
      rename: (session: SessionRecord, title: string) => actions.rename(session, title, onUpdated),
      remove: (sessionId: string) => actions.remove(sessionId, () => onRemoved?.(sessionId)),
      recordUpdate: (session: SessionRecord) => {
        actions.recordUpdate(session);
        onUpdated?.(session);
      },
    }),
    [actions, onRemoved, onUpdated],
  );
}

export function useSessionMenuActions({ onRemoved, onUpdated, assistant }: SessionMenuOptions = {}): SessionMenuActions {
  const actions = useScopedSessionActions();
  const confirmed = useConfirmedActions(actions, { onRemoved, onUpdated });
  const [dialog, setDialog] = useState<HomeDialog | null>(null);
  const onAction = (action: SessionAction, session: SessionRecord) => {
    if (action === "pin" || action === "unpin") void confirmed.setPinned(session.id, action === "pin");
    else setDialog({ kind: action, session });
  };

  return {
    onAction,
    openDialog: setDialog,
    rename: confirmed.rename,
    reattach: actions.reattach,
    recordUpdate: confirmed.recordUpdate,
    dialogs: <SessionDialogs dialog={dialog} actions={confirmed} assistant={assistant} onClose={() => setDialog(null)} />,
  };
}
