"use client";

import { useMemo } from "react";

import { useSessionHistory, useMergedSessionPage } from "@waypoint/web-core/sessionHistory";
import { HOME_HIDDEN_SOURCES } from "@waypoint/web-core/sessionSections";
import type { SessionRecord } from "@waypoint/web-core/types";

import { useSessionsData, useShellData } from "@/lib/shell-data";
import { useShallowStable } from "@/lib/useShallowStable";
import { useStableList } from "@/lib/useStableList";

export const EXITED_PAGE_SIZE = 10;

// What a list needs to show the rest of its exited sessions.
export interface ExitedPaging {
  loading: boolean;
  failed: boolean;
  onRetry: () => void;
  hasMore: boolean;
  onMore: () => void;
}

// One server's exited sessions, or its matches of a search.
export interface ExitedRead {
  // All of them: the ones in hand and the history not loaded.
  count: number;
  // The first of them, up to the limit asked.
  items: SessionRecord[];
  // The rows in hand, shown or not: all there are to show where no more can be read.
  held: number;
  total: number;
  loading: boolean;
  failed: boolean;
  retry: () => void;
  // The count of the history is still on its way.
  counting: boolean;
}

interface ExitedOptions {
  // The query typed, or "" for the plain Exited group.
  query: string;
  // The query the count is of: the typed one where the count names the matches.
  countQuery?: string;
  // The exited sessions the live list still carries.
  live: SessionRecord[];
  // Rows that lead the page: pinned exited sessions, or pinned search matches.
  lead: SessionRecord[];
  // Whether to load the rows; the count is always kept.
  enabled: boolean;
  limit: number;
}

// The server in scope's exited sessions: the ones its live list carries and the history it pages,
// with a count that stays fresh while the rows are not loaded.
export function useExitedPage({ query, countQuery = "", live, lead, enabled, limit }: ExitedOptions): ExitedRead {
  const { host, token } = useShellData();
  const feed = useSessionsData();
  const common = {
    host,
    token,
    revision: feed.historyRevision,
    excludeSources: HOME_HIDDEN_SOURCES,
  };
  const counted = useSessionHistory({ ...common, query: countQuery, withItems: false });
  const history = useSessionHistory({ ...common, query, withItems: true, enabled, pageSize: EXITED_PAGE_SIZE });
  // A session pinned a moment ago can still be in the cached history.
  const rest = useMemo(() => {
    const leading = new Set(lead.map((session) => session.id));
    return history.items.filter((session) => !leading.has(session.id));
  }, [history.items, lead]);
  const listed = useMergedSessionPage(live, { ...history, items: rest }, true, 1, limit, lead);
  return useShallowStable({
    // History holds no pinned session, so the leading rows add to the count.
    count: lead.length + live.length + (counted.total ?? 0),
    items: useStableList(listed.items),
    held: lead.length + live.length + rest.length,
    total: listed.total,
    loading: history.pending || listed.filling,
    failed: Boolean(history.error),
    retry: history.retry,
    counting: counted.total === null && !counted.error,
  });
}
