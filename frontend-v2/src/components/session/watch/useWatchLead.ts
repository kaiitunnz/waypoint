"use client";

import { useEffect, useMemo, useState } from "react";

import { fetchSessionsByIds } from "@waypoint/web-core/api";
import { leadNeedsRead, lookupLead, type LeadLookup } from "@waypoint/web-core/session/contextWatch";
import type { ContextWatchSummary, SessionRecord } from "@waypoint/web-core/types";

import { useSessionsData, useShellData } from "@/lib/shell-data";

// What was last read for each lead outside the feed, by server, kept across the surfaces that
// mount and unmount a lead line, so a reopened popover names the lead at once while it reads again.
const READ = new Map<string, Map<string, SessionRecord | null>>();

const readFrom = (host: string) => {
  let leads = READ.get(host);
  if (!leads) {
    leads = new Map();
    READ.set(host, leads);
  }
  return leads;
};

export function useWatchLead(summary: ContextWatchSummary, sessionId: string | null): LeadLookup {
  const { host, token } = useShellData();
  const { sessions, historyRevision } = useSessionsData();
  const [fetched, setFetched] = useState<ReadonlyMap<string, SessionRecord | null>>(() => new Map(readFrom(host)));
  const leadId = summary.lead_id;
  const gone = Boolean(summary.lead_gone);
  const needsRead = leadNeedsRead(sessions, leadId, sessionId);

  // Read again when the lead goes and when the history changes: a lead that exited may since
  // have been deleted.
  useEffect(() => {
    if (!needsRead) return;
    let cancelled = false;
    fetchSessionsByIds(host, token, [leadId])
      .then((records) => {
        const leads = readFrom(host).set(leadId, records[0] ?? null);
        if (!cancelled) setFetched(new Map(leads));
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [host, token, leadId, gone, needsRead, historyRevision]);

  return useMemo(() => lookupLead(sessions, leadId, fetched), [sessions, leadId, fetched]);
}
