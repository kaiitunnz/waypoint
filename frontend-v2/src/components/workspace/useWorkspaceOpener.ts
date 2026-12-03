"use client";

import { useCallback, type MutableRefObject } from "react";

import { useWorkspaceOpenRequests } from "@waypoint/web-core/hooks/useWorkspaceOpenRequests";

import { useToast } from "@/components/ui/Toast";
import { handleAuthFailure } from "@/lib/auth";

import type { WorkspaceBridge } from "./WorkspaceProvider";

interface WorkspaceOpenerOptions {
  host: string;
  token: string;
  sessionId: string;
  // The session's working directory, which a path of the transcript is read against.
  cwd: string;
  bridgeRef: MutableRefObject<WorkspaceBridge | null>;
  // Brings up the surface that shows the explorer, before something opens in it.
  onShow?: () => void;
}

// What the transcript's links and a preview's Markdown call to open a path in the explorer: a file or a
// folder as printed, or a changed file's diff.
export function useWorkspaceOpener({ host, token, sessionId, cwd, bridgeRef, onShow }: WorkspaceOpenerOptions) {
  const { toast } = useToast();
  const { openResolved, openFile } = useWorkspaceOpenRequests({
    host,
    token,
    sessionId,
    onOpen: (event) => {
      onShow?.();
      if (event.kind === "root") return;
      bridgeRef.current?.open({ kind: event.kind, path: event.path, mode: event.mode });
    },
    onAuthFailure: handleAuthFailure,
    onUnresolved: (_href, { fromBareText }) => {
      if (!fromBareText) toast({ message: "Not in the workspace", tone: "error", key: "workspace-open" });
    },
  });
  const openPath = useCallback((href: string, options?: { bare?: boolean }) => void openResolved(href, { fromBareText: options?.bare }), [openResolved]);
  // A file git lists opens on its diff as it is, deleted or not; any other goes through the server's resolver.
  const openDiff = useCallback(
    (printed: string) => {
      const listed = bridgeRef.current?.listedChange(printed, cwd);
      if (listed) openFile(listed, "diff");
      else void openResolved(printed, { mode: "diff" });
    },
    [bridgeRef, cwd, openFile, openResolved],
  );
  return { openPath, openDiff, openResolved };
}
