"use client";

import { useEffect, useMemo, useState } from "react";

import { fetchSessionsByIds } from "@waypoint/web-core/api";
import { lookupLead, type LeadLookup } from "@waypoint/web-core/session/contextWatch";
import type { ContextWatchSummary, SessionRecord } from "@waypoint/web-core/types";

import { useSessionsData, useShellData } from "@/lib/shell-data";

// The live feed lists live and pinned sessions only, so a lead that has exited is
// read once by id: it exists (exited) or it is gone (deleted).
export function useWatchLead(summary: ContextWatchSummary): LeadLookup {
  const { host, token } = useShellData();
  const { sessions } = useSessionsData();
  const [fetched, setFetched] = useState<ReadonlyMap<string, SessionRecord | null>>(new Map());
  const leadId = summary.lead_id;
  const gone = Boolean(summary.lead_gone);
  const feedLoaded = sessions !== null;
  const inFeed = sessions?.some((session) => session.id === leadId) ?? false;

  useEffect(() => {
    if (!feedLoaded || inFeed) return;
    let cancelled = false;
    fetchSessionsByIds(host, token, [leadId])
      .then((records) => {
        if (!cancelled) setFetched((prev) => new Map(prev).set(leadId, records[0] ?? null));
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [host, token, leadId, gone, feedLoaded, inFeed]);

  return useMemo(() => lookupLead(sessions, leadId, fetched), [sessions, leadId, fetched]);
}
