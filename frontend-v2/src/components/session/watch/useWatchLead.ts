"use client";

import { useEffect, useMemo, useState } from "react";

import { fetchSessionsByIds } from "@waypoint/web-core/api";
import { leadNeedsRead, lookupLead, type LeadLookup } from "@waypoint/web-core/session/contextWatch";
import type { ContextWatchSummary, SessionRecord } from "@waypoint/web-core/types";

import { useSessionsData, useShellData } from "@/lib/shell-data";

// What was last read for each lead outside the feed, kept across the surfaces that mount and
// unmount a lead line, so a reopened popover names the lead at once while it reads again.
const READ = new Map<string, SessionRecord | null>();

// The live feed lists live and pinned sessions only, so a lead that has exited is read once by
// id: it exists (exited) or it is gone (deleted).
export function useWatchLead(summary: ContextWatchSummary): LeadLookup {
  const { host, token } = useShellData();
  const { sessions } = useSessionsData();
  const [fetched, setFetched] = useState<ReadonlyMap<string, SessionRecord | null>>(() => new Map(READ));
  const leadId = summary.lead_id;
  const gone = Boolean(summary.lead_gone);
  const needsRead = leadNeedsRead(sessions, leadId);

  // Read again when the lead goes: a lead that exited may since have been deleted.
  useEffect(() => {
    if (!needsRead) return;
    let cancelled = false;
    fetchSessionsByIds(host, token, [leadId])
      .then((records) => {
        READ.set(leadId, records[0] ?? null);
        if (!cancelled) setFetched(new Map(READ));
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [host, token, leadId, gone, needsRead]);

  return useMemo(() => lookupLead(sessions, leadId, fetched), [sessions, leadId, fetched]);
}
