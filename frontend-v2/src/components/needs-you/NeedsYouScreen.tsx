"use client";

import { useSearchParams, useSelectedLayoutSegment } from "next/navigation";
import { Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";

import { useResizablePane } from "@waypoint/web-core/hooks/useResizablePane";
import { decodeNeedsId } from "@waypoint/web-core/needsYou";
import type { PaneWidthConfig } from "@waypoint/web-core/paneResize";
import { SERVER_PARAM } from "@waypoint/web-core/shellNav";

import { AskLocksProvider } from "@/components/sessions/AskLocks";
import { EmptyState } from "@/components/ui/EmptyState";
import { cx } from "@/lib/cx";
import { useMultiColumn } from "@/lib/layout";
import { useServerRouter } from "@/lib/server-router";

import { NeedsYouContext } from "./NeedsYouContext";
import { QueuePane } from "./QueuePane";
import styles from "./NeedsYouScreen.module.css";

// Kept in an item's history entry: the queue is the entry under it.
const OVER_QUEUE = "needsYouOverQueue";

const QUEUE_WIDTH: PaneWidthConfig = {
  storageKey: "waypoint.inboxSidebarWidth",
  defaultWidth: 400,
  min: 300,
  max: 560,
  snap: 14,
};

// Reads the open item's server off its link, apart, so the screen itself renders without it.
function SelectedServer({ onRead }: { onRead: (ref: string | null) => void }) {
  const ref = useSearchParams().get(SERVER_PARAM);
  useLayoutEffect(() => onRead(ref), [ref, onRead]);
  return null;
}

// Both panes stay mounted in every layout, so a half-written answer survives a resize
// and the queue keeps its place.
export function NeedsYouScreen({ children }: { children: ReactNode }) {
  const router = useServerRouter();
  const segment = useSelectedLayoutSegment();
  const selected = segment ? decodeNeedsId(segment) : null;
  const columns = useMultiColumn();
  const [selectedServer, setSelectedServer] = useState<string | null>(null);
  const pane = useResizablePane(QUEUE_WIDTH);

  // The pane scrolls for every item in turn; each one starts at its top.
  const detail = useRef<HTMLDivElement>(null);
  useEffect(() => {
    detail.current?.scrollTo(0, 0);
  }, [selected]);

  // Each item entry records, when first shown, whether the queue is the entry under it.
  // The record stays with the entry, which outlives this screen. Only the single column
  // pushes; a row beside the item replaces its entry, and so takes over its record.
  const previous = useRef<string | null | undefined>(undefined);
  const overQueue = useRef(false);
  useEffect(() => {
    const state = window.history.state;
    if (selected !== null && state && !(OVER_QUEUE in state)) {
      const over = previous.current === null ? !columns : columns && overQueue.current;
      window.history.replaceState({ ...state, [OVER_QUEUE]: over }, "");
    }
    overQueue.current = Boolean(window.history.state?.[OVER_QUEUE]);
    previous.current = selected;
  }, [selected, columns]);

  const leave = useCallback(() => {
    if (!columns && window.history.state?.[OVER_QUEUE]) router.back();
    else router.replace("/inbox", { scroll: false });
  }, [columns, router]);

  const context = useMemo(() => ({ columns, selected, selectedServer, leave }), [columns, selected, selectedServer, leave]);

  return (
    <AskLocksProvider>
      <Suspense fallback={null}>
        <SelectedServer onRead={setSelectedServer} />
      </Suspense>
      <NeedsYouContext.Provider value={context}>
        <div
          className={cx(styles.screen, columns && styles.split)}
          style={columns ? ({ "--queue-width": `${pane.rendered}px` } as CSSProperties) : undefined}
        >
          <section className={cx(styles.queue, !columns && selected !== null && styles.off)} aria-label="Needs-you queue">
            <QueuePane />
            {columns ? (
              <div
                className={styles.resizer}
                role="separator"
                aria-orientation="vertical"
                aria-label="Resize queue"
                aria-valuenow={pane.rendered}
                aria-valuemin={QUEUE_WIDTH.min}
                aria-valuemax={QUEUE_WIDTH.max}
                tabIndex={0}
                onPointerDown={pane.startDrag}
                onKeyDown={pane.onKeyDown}
              />
            ) : null}
          </section>
          <div ref={detail} className={cx(styles.detail, !columns && selected === null && styles.off)}>
            {children}
            {columns && selected === null ? (
              <div className={styles.placeholder}>
                <EmptyState title="No item selected" />
              </div>
            ) : null}
          </div>
        </div>
      </NeedsYouContext.Provider>
    </AskLocksProvider>
  );
}
