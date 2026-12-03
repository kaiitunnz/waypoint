"use client";

import Image from "next/image";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";

import { WorkspaceExplorer } from "@/components/WorkspaceExplorer";
import { ThemeToggle } from "@/components/ThemeToggle";
import { fetchSession } from "@waypoint/web-core/api";
import { humaniseBackend, useBackendCatalog } from "@waypoint/web-core/backends";
import { useWorkspaceOpenRequests } from "@waypoint/web-core/hooks/useWorkspaceOpenRequests";
import { readHost, readToken } from "@waypoint/web-core/store";
import { useTheme } from "@/lib/theme";
import type { SessionRecord } from "@waypoint/web-core/types";

export default function SessionFilesPage() {
  const params = useParams<{ id: string }>();
  const searchParams = useSearchParams();
  const { theme } = useTheme();
  const [host, setHost] = useState("");
  const [token, setToken] = useState("");
  const [sessionId, setSessionId] = useState("");
  const [initialPath, setInitialPath] = useState<string | undefined>(undefined);
  const [initialDir, setInitialDir] = useState<string | undefined>(undefined);
  const [session, setSession] = useState<SessionRecord | null>(null);
  const catalog = useBackendCatalog(host || null, token || null, null);
  const rawPath = searchParams.get("path");
  // A path that does not resolve (or a failed login) leaves the explorer unseeded.
  const { openResolved } = useWorkspaceOpenRequests({
    host,
    token,
    sessionId,
    onOpen: (event) => {
      if (event.kind === "root") return;
      setInitialPath(event.kind === "file" ? event.path : undefined);
      setInitialDir(event.kind === "dir" ? event.path : undefined);
    },
  });

  useEffect(() => {
    const id = params.id;
    const h = readHost();
    const t = readToken();
    setSessionId(id);
    setHost(h);
    setToken(t);

    let cancelled = false;
    if (h && t && id) {
      fetchSession(h, t, id)
        .then((s) => {
          if (!cancelled) setSession(s);
        })
        .catch(() => {
          // Title is decorative here; ignore failures.
        });
    }

    return () => {
      cancelled = true;
    };
  }, [params, searchParams]);

  useEffect(() => {
    if (rawPath && host && token && sessionId) void openResolved(rawPath);
  }, [rawPath, host, token, sessionId, openResolved]);

  // Match the session page's tab-title format (`<backend> · <title>`), with a
  // "· Files" marker so the two tabs stay distinguishable. Restore the previous
  // title on unmount, as SessionDetail does.
  useEffect(() => {
    if (!session) return;
    const prev = document.title;
    document.title = `${humaniseBackend(session.backend, catalog)} · ${session.title} · Files`;
    return () => {
      document.title = prev;
    };
  }, [session, catalog]);

  return (
    <div className="wp-page">
      <header className="app-bar">
        <div className="app-bar-brand">
          <Link className="app-bar-mark" href="/" aria-label="Waypoint home">
            <Image
              src={theme === "light" ? "/waypoint-light.svg" : "/waypoint.svg"}
              alt=""
              width={38}
              height={38}
              priority
            />
          </Link>
          <div className="app-bar-titles">
            <p className="app-bar-eyebrow">Waypoint · files</p>
            <h1 className="app-bar-title">{session?.title || "Workspace files"}</h1>
          </div>
        </div>
        <div className="app-bar-meta">
          {sessionId ? (
            <Link className="back-link" href={`/session/${sessionId}`}>
              ← back to session
            </Link>
          ) : null}
          <ThemeToggle />
        </div>
      </header>
      {host && token && sessionId ? (
        <WorkspaceExplorer
          host={host}
          token={token}
          sessionId={sessionId}
          initialPath={initialPath}
          initialDir={initialDir}
        />
      ) : null}
    </div>
  );
}
