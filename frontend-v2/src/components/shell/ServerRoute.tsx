"use client";

import { useSearchParams } from "next/navigation";
import { Fragment, useEffect, useState, type ReactNode } from "react";

import { resolveRouteServer, type RouteServer } from "@waypoint/web-core/merged";
import { findServer, serverRef, type SavedServer } from "@waypoint/web-core/servers";
import { SERVER_PARAM } from "@waypoint/web-core/shellNav";

import { useAuth } from "@/lib/auth";
import { useAllServerData, usePageClock } from "@/lib/server-connections";
import { useServerRouter } from "@/lib/server-router";
import { useShellData } from "@/lib/shell-data";

import { ScopeAlive } from "./ScopeAlive";
import { SignedOutServer, UnknownServer } from "./ServerNotices";
import { ServerScope } from "./ServerScope";
import { Splash } from "./Splash";

// Next takes in a URL written by hand only where its history state lacks the router's own marks.
function writeUrl(url: URL) {
  const state = { ...(window.history.state as Record<string, unknown> | null) };
  delete state.__NA;
  delete state._N;
  window.history.replaceState(state, "", url);
}

// A page of one server's: the one its link names, else the tab's, held for as long as the page is
// up. `id` names what the page shows on that server.
export function ServerRoute({ id, children }: { id: string; children: ReactNode }) {
  const ref = useSearchParams().get(SERVER_PARAM) || null;
  const router = useServerRouter();
  const { servers, current, token } = useAuth();
  const all = useAllServerData();
  const [bound, setBound] = useState<{ id: string; key: string } | null>(null);

  const held = bound?.id === id ? bound.key : null;
  const kept = held === null ? undefined : servers.find((server) => server.key === held);
  const mayStillSay = (server: SavedServer) => {
    const data = all.get(server.key);
    return !data || (!data.identified && data.shell.standing !== "away" && data.shell.standing !== "needs-https");
  };
  // The server held stays, signed out or not, until the link names another.
  const route: RouteServer<SavedServer> =
    kept && (ref === null || findServer(servers, ref)?.key === kept.key)
      ? { status: "found", server: kept }
      : resolveRouteServer(ref, servers, current?.key ?? null, mayStillSay);
  const found = route.status === "found" ? route.server : null;
  if (found && found.key !== held) setBound({ id, key: found.key });

  // The page's server has left the list.
  const left = held !== null && !kept && !found;
  useEffect(() => {
    if (left) router.replace("/");
  }, [left, router]);

  // A link that names none comes to name the server it opened on, so a reload and Back return there.
  const named = found ? serverRef(found) : null;
  useEffect(() => {
    if (named === null) return;
    const url = new URL(window.location.href);
    if (url.searchParams.has(SERVER_PARAM)) return;
    url.searchParams.set(SERVER_PARAM, named);
    writeUrl(url);
  }, [named]);

  if (route.status === "pending" || left) return <Splash />;
  if (!found) return <UnknownServer />;
  if (!(found.key === current?.key ? token : found.token)) return <SignedOutServer server={found} />;
  return (
    <ServerScope server={found.key}>
      <Fragment key={`${found.key} ${id}`}>
        <Page>{children}</Page>
      </Fragment>
    </ServerScope>
  );
}

function Page({ children }: { children: ReactNode }) {
  usePageClock(useShellData().host);
  return <ScopeAlive>{children}</ScopeAlive>;
}
