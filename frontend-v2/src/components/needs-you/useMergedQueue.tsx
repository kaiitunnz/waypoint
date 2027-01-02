"use client";

import { useMemo, type ReactNode } from "react";

import { useServerNow } from "@waypoint/web-core/hooks/useServerNow";
import type { InboxStatusFilter } from "@waypoint/web-core/inbox";
import { mergeQueues, type MergedEntry } from "@waypoint/web-core/merged";
import type { SourceFilter } from "@waypoint/web-core/needsYou";

import { EachServer } from "@/components/shell/EachServer";
import { usePublished, useServerReads, type ListedServer, type Publish } from "@/lib/listed-servers";
import { useShellData } from "@/lib/shell-data";
import { useShallowStable } from "@/lib/useShallowStable";

import { useQueue } from "./useQueue";

// One server's queue.
export type QueueRead = ReturnType<typeof useQueue> & { retryGates: () => void };

interface ReaderProps {
  status: InboxStatusFilter;
  source: SourceFilter;
  q: string;
  publish: Publish<QueueRead>;
}

function QueueReader({ status, source, q, publish }: ReaderProps) {
  const { retryGates } = useShellData();
  const now = useServerNow(30_000);
  const read = useQueue(status, source, q, now);
  const list = useShallowStable(read.list);
  const resolved = useShallowStable(read.resolved);
  usePublished(publish, useShallowStable({ ...read, list, resolved, retryGates }));
  return null;
}

export interface QueuePart {
  server: ListedServer;
  read: QueueRead;
}

interface MergedQueue {
  // Render these, which read each server.
  readers: ReactNode;
  // The servers read so far.
  parts: QueuePart[];
  entries: MergedEntry[];
  todayEntries: MergedEntry[];
}

export function useMergedQueue(servers: readonly ListedServer[], status: InboxStatusFilter, source: SourceFilter, q: string): MergedQueue {
  const [reads, publish] = useServerReads<QueueRead>();
  const parts = useMemo(
    () =>
      servers.flatMap((server) => {
        const read = reads.get(server.saved.key);
        return read ? [{ server, read }] : [];
      }),
    [servers, reads],
  );
  const entries = useMemo(() => mergeQueues(parts.map(({ server, read }) => ({ server: server.tag, entries: read.entries }))), [parts]);
  const todayEntries = useMemo(
    () => mergeQueues(parts.map(({ server, read }) => ({ server: server.tag, entries: read.todayEntries }))),
    [parts],
  );
  return {
    readers: (
      <EachServer servers={servers}>{() => <QueueReader status={status} source={source} q={q} publish={publish} />}</EachServer>
    ),
    parts,
    entries,
    todayEntries,
  };
}
