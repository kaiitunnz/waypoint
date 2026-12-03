"use client";

import { useMemo, useState } from "react";

import { summarizeChanges, type ChangesSummary } from "../session/changesSummary";
import { useFocusRefresh } from "./useFocusRefresh";
import { useWorkspaceGit } from "./useWorkspaceGit";

// The workspace's git status, reloaded when `refreshKey` changes (such as at the end of a
// turn) and when the window returns to view. Null while loading and where git status is
// unavailable (off, no repository); a failed refresh keeps the last result.
export function useWorkspaceGitStatus(host: string, token: string, sessionId: string, refreshKey: string): ChangesSummary | null {
  const [focusTick, setFocusTick] = useState(0);
  useFocusRefresh(() => setFocusTick((tick) => tick + 1));
  const { status } = useWorkspaceGit({ host, token, sessionId, refreshKey: `${refreshKey}:${focusTick}`, keepOnError: true });
  return useMemo(() => summarizeChanges(status), [status]);
}
