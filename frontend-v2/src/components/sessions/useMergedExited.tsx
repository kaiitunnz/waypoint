"use client";

import { useMemo, useState, type ReactNode } from "react";

import { mergeExited, sessionRow, sessionsByServer, type SessionRow } from "@waypoint/web-core/merged";
import type { SessionRecord } from "@waypoint/web-core/types";

import { EachServer } from "@/components/shell/EachServer";
import { usePublished, useServerReads, type ListedServer, type Publish } from "@/lib/listed-servers";

import { EXITED_PAGE_SIZE, useExitedPage, type ExitedPaging, type ExitedRead } from "./useExitedPage";

const NONE: SessionRecord[] = [];

// The pages shown, for a list that mounts again on every session switch.
let remembered = EXITED_PAGE_SIZE;

function ExitedReader({ publish, ...options }: Parameters<typeof useExitedPage>[0] & { publish: Publish<ExitedRead> }) {
  usePublished(publish, useExitedPage(options));
  return null;
}

interface MergedExitedOptions {
  servers: readonly ListedServer[];
  query: string;
  // The query the count is of: the typed one where the count names the matches.
  countQuery?: string;
  // The exited sessions the live lists still carry.
  live: readonly SessionRow[];
  // Rows that lead the list, in `leadOrder`.
  lead: readonly SessionRow[];
  leadOrder: (a: SessionRow, b: SessionRow) => number;
  enabled: boolean;
  // Keep how many pages are shown across remounts of the plain Exited group.
  remember?: boolean;
}

export interface MergedExited {
  // Render these, which read each server.
  readers: ReactNode;
  count: number;
  // One server's share of the count, by its key.
  countOf: (server: string) => number;
  rows: SessionRow[];
  total: number;
  // The count of a server heard from is still on its way.
  counting: boolean;
  paging: ExitedPaging;
}

// The exited sessions of every server listed, as one list.
export function useMergedExited({ servers, query, countQuery, live, lead, leadOrder, enabled, remember }: MergedExitedOptions): MergedExited {
  // A new query starts from the first page again.
  const [paged, setPaged] = useState({ query, limit: remember ? remembered : EXITED_PAGE_SIZE });
  if (paged.query !== query) setPaged({ query, limit: EXITED_PAGE_SIZE });
  const limit = paged.query === query ? paged.limit : EXITED_PAGE_SIZE;

  const [reads, publish] = useServerReads<ExitedRead>();
  const liveOf = useMemo(() => sessionsByServer(live), [live]);
  const leadOf = useMemo(() => sessionsByServer(lead), [lead]);
  const merged = useMemo(() => {
    const parts = servers.flatMap(({ tag }) => {
      const read = reads.get(tag.key);
      return read ? [{ rows: read.items.map((session) => sessionRow(tag, session)), total: read.total }] : [];
    });
    return mergeExited(parts, limit, leadOrder);
  }, [servers, reads, limit, leadOrder]);

  // A server not heard from keeps the rows it had: its loading and failing say nothing more.
  const answering = servers.filter((server) => !server.stale);
  const heard = answering.flatMap(({ saved }) => {
    const read = reads.get(saved.key);
    return read ? [read] : [];
  });
  const countOf = (server: string) => reads.get(server)?.count ?? 0;
  // A server not heard from has no more to show than the rows in hand.
  const reachable = servers.reduce((sum, { saved, stale }) => {
    const read = reads.get(saved.key);
    return sum + (read ? (stale ? read.held : read.total) : 0);
  }, 0);

  return {
    readers: (
      <EachServer servers={servers}>
        {({ saved }) => (
          <ExitedReader
            query={query}
            countQuery={countQuery}
            live={liveOf.get(saved.key) ?? NONE}
            lead={leadOf.get(saved.key) ?? NONE}
            enabled={enabled}
            limit={limit}
            publish={publish}
          />
        )}
      </EachServer>
    ),
    count: servers.reduce((sum, { saved }) => sum + countOf(saved.key), 0),
    countOf,
    rows: merged.rows,
    total: merged.total,
    counting: answering.some(({ saved }) => reads.get(saved.key)?.counting ?? true),
    paging: {
      loading: heard.some((read) => read.loading),
      failed: heard.some((read) => read.failed),
      onRetry: () => heard.filter((read) => read.failed).forEach((read) => read.retry()),
      hasMore: merged.rows.length < reachable,
      onMore: () => {
        if (remember) remembered = limit + EXITED_PAGE_SIZE;
        setPaged({ query, limit: limit + EXITED_PAGE_SIZE });
      },
    },
  };
}
