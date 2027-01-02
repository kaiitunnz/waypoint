"use client";

import { useMemo, type ReactNode } from "react";

import type { SessionActivity } from "@waypoint/web-core/activity";
import { useSessionActivity, type SessionActivities } from "@waypoint/web-core/hooks/useSessionActivity";
import { sessionsByServer, type SessionRow } from "@waypoint/web-core/merged";
import type { SessionRecord } from "@waypoint/web-core/types";

import { EachServer } from "@/components/shell/EachServer";
import { usePublished, useServerReads, type ListedServer, type Publish } from "@/lib/listed-servers";
import { useShellData } from "@/lib/shell-data";

const NONE: SessionRecord[] = [];

interface ReaderProps {
  sessions: SessionRecord[];
  enabled: boolean;
  publish: Publish<SessionActivities>;
}

function ActivityReader({ sessions, enabled, publish }: ReaderProps) {
  const { host, token } = useShellData();
  usePublished(publish, useSessionActivity(host, token, sessions, enabled));
  return null;
}

interface MergedActivities {
  // Render these, which read each server.
  readers: ReactNode;
  activityOf: (row: SessionRow) => SessionActivity | null | undefined;
}

// The activity lines of `rows`, each read from its own server.
export function useMergedActivities(servers: readonly ListedServer[], rows: readonly SessionRow[], enabled: boolean): MergedActivities {
  const [reads, publish] = useServerReads<SessionActivities>();
  const rowsOf = useMemo(() => sessionsByServer(rows), [rows]);
  return {
    readers: (
      <EachServer servers={servers}>
        {({ saved }) => <ActivityReader sessions={rowsOf.get(saved.key) ?? NONE} enabled={enabled} publish={publish} />}
      </EachServer>
    ),
    activityOf: (row) => reads.get(row.server.key)?.get(row.session.id),
  };
}
