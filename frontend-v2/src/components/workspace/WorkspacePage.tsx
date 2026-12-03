"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { fetchSession } from "@waypoint/web-core/api";
import { useBackendCatalog } from "@waypoint/web-core/backends";
import { useWorkspaceOpenRequests } from "@waypoint/web-core/hooks/useWorkspaceOpenRequests";
import { agentLabel } from "@waypoint/web-core/sessionPresentation";
import { sessionHref } from "@waypoint/web-core/shellNav";
import type { SessionRecord } from "@waypoint/web-core/types";

import { PathLabel } from "@/components/session/cards/PathLabel";
import { SessionContextProvider } from "@/components/session/SessionContext";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { handleAuthFailure } from "@/lib/auth";
import { useShellData } from "@/lib/shell-data";

import { ExplorerLayout } from "./ExplorerLayout";
import styles from "./WorkspacePage.module.css";
import { WorkspaceProvider, type WorkspaceBridge } from "./WorkspaceProvider";

interface WorkspacePageProps {
  id: string;
  // What `?path=` asked for: absolute, `~/` or relative to the workspace; a file or a folder.
  path?: string;
}

// The explorer on a page of its own, for a deep link and for "Open in full page".
export function WorkspacePage({ id, path }: WorkspacePageProps) {
  const { host, token } = useShellData();
  const catalog = useBackendCatalog(host, token, null);
  const { toast } = useToast();
  const [session, setSession] = useState<SessionRecord | null>(null);
  const bridgeRef = useRef<WorkspaceBridge | null>(null);
  const wantDiff = useRef(false);

  useEffect(() => {
    let current = true;
    fetchSession(host, token, id)
      .then((loaded) => {
        if (current) setSession(loaded);
      })
      .catch(() => {
        // The title is decoration here.
      });
    return () => {
      current = false;
    };
  }, [host, token, id]);

  const agent = session ? agentLabel(session, catalog) || "Agent" : "Agent";
  useEffect(() => {
    if (!session) return;
    const previous = document.title;
    document.title = `${agent} · ${session.title} · Files`;
    return () => {
      document.title = previous;
    };
  }, [session, agent]);

  const { openResolved } = useWorkspaceOpenRequests({
    host,
    token,
    sessionId: id,
    onOpen: (event) => {
      if (event.kind === "root") return;
      bridgeRef.current?.open({ kind: event.kind, path: event.path, mode: wantDiff.current ? "diff" : "content" });
      wantDiff.current = false;
    },
    onAuthFailure: handleAuthFailure,
    onUnresolved: (_href, { fromBareText }) => {
      wantDiff.current = false;
      if (!fromBareText) toast({ message: "Not in the workspace", tone: "error", key: "workspace-open" });
    },
  });

  // `?path=` opens at arrival and again when a link on this page changes it.
  useEffect(() => {
    if (path) void openResolved(path);
  }, [path, openResolved]);

  const openPath = useCallback(
    (href: string, options?: { bare?: boolean }) => {
      wantDiff.current = false;
      void openResolved(href, { fromBareText: options?.bare });
    },
    [openResolved],
  );
  const openDiff = useCallback(
    (diffPath: string) => {
      wantDiff.current = true;
      void openResolved(diffPath);
    },
    [openResolved],
  );
  // Markdown in a preview links to other files of the workspace.
  const context = useMemo(
    () => ({ host, token, sessionId: id, cwd: session?.cwd ?? "", agentName: agent, full: false, structured: true, openFiles: null, openPath, openDiff }),
    [host, token, id, session?.cwd, agent, openPath, openDiff],
  );

  return (
    <SessionContextProvider value={context}>
      <WorkspaceProvider host={host} token={token} sessionId={id} active statusKey={session?.status ?? ""} bridgeRef={bridgeRef} onAuthFailure={handleAuthFailure}>
        <div className={styles.screen}>
          <header className={styles.bar}>
            <Link href={sessionHref(id)} className={styles.back} aria-label="Back to the session">
              <Icon name="chevron-left" size={22} />
            </Link>
            <div className={styles.titles}>
              <h1 className={styles.title}>{session?.title ?? "Workspace"}</h1>
              {session ? <PathLabel dir={session.worktree_path ?? session.cwd} base="" full={session.worktree_path ?? session.cwd} className={styles.root} /> : null}
            </div>
          </header>
          <ExplorerLayout />
        </div>
      </WorkspaceProvider>
    </SessionContextProvider>
  );
}
