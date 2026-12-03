"use client";

import { useCallback, useEffect, useRef } from "react";

import { isAuthError, resolveWorkspacePath } from "../api";
import type { PreviewMode } from "../workspace/openTarget";

export type WorkspaceOpenEvent = { kind: "file" | "dir"; path: string; seq: number; mode?: PreviewMode } | { kind: "root"; seq: number };

export interface WorkspaceOpenRequestsOptions {
  host: string;
  token: string;
  sessionId: string;
  onOpen: (event: WorkspaceOpenEvent) => void;
  onAuthFailure?: () => void;
  // A path the workspace does not resolve. `fromBareText` marks a link made out of plain text, which
  // stays inert.
  onUnresolved?: (href: string, options: { fromBareText: boolean }) => void;
}

export interface WorkspaceOpenRequests {
  // Sends a path from the transcript (absolute, `~/` or relative) through the server's resolver: a file
  // opens its preview, as its Content unless `mode` asks for its Diff, and a folder is revealed.
  openResolved: (href: string, options?: { fromBareText?: boolean; mode?: PreviewMode }) => Promise<void>;
  // Opens a file of the workspace by its path from the root, as its Content unless `mode` asks for its Diff.
  openFile: (path: string, mode?: PreviewMode) => void;
  openRoot: () => void;
}

// Requests to open something in the explorer. Each takes the next sequence number, and an answer for
// a request a later one has superseded is dropped, so a slow resolve cannot override the last click.
export function useWorkspaceOpenRequests({ host, token, sessionId, onOpen, onAuthFailure, onUnresolved }: WorkspaceOpenRequestsOptions): WorkspaceOpenRequests {
  const sequence = useRef(0);
  const callbacks = useRef({ onOpen, onAuthFailure, onUnresolved });
  useEffect(() => {
    callbacks.current = { onOpen, onAuthFailure, onUnresolved };
  });

  const openFile = useCallback((path: string, mode?: PreviewMode) => {
    callbacks.current.onOpen({ kind: "file", path, seq: ++sequence.current, mode });
  }, []);

  const openRoot = useCallback(() => {
    callbacks.current.onOpen({ kind: "root", seq: ++sequence.current });
  }, []);

  const openResolved = useCallback(
    async (href: string, options?: { fromBareText?: boolean; mode?: PreviewMode }) => {
      const seq = ++sequence.current;
      try {
        const resolved = await resolveWorkspacePath(host, token, sessionId, href);
        if (sequence.current !== seq) return;
        callbacks.current.onOpen({ kind: resolved.kind, path: resolved.path, seq, mode: options?.mode });
      } catch (e) {
        if (sequence.current !== seq) return;
        if (isAuthError(e)) {
          callbacks.current.onAuthFailure?.();
          return;
        }
        callbacks.current.onUnresolved?.(href, { fromBareText: Boolean(options?.fromBareText) });
      }
    },
    [host, token, sessionId],
  );

  return { openResolved, openFile, openRoot };
}
