"use client";

import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from "react";

import { useClientNow } from "@waypoint/web-core/hooks/useServerNow";
import {
  askSessionKeys,
  mergeAsks,
  mergeExited,
  rankRows,
  serverTime,
  sessionRow,
  sessionRowKey,
  standingStale,
  type SessionRow,
} from "@waypoint/web-core/merged";
import { sessionHref } from "@waypoint/web-core/shellNav";
import { stepSelection, SWITCHER_SECTION_LABELS, type RankedEntry } from "@waypoint/web-core/switcher";
import type { SessionRecord } from "@waypoint/web-core/types";

import { EachServer } from "@/components/shell/EachServer";
import { ServerScope } from "@/components/shell/ServerScope";
import { ShowsServer } from "@/components/shell/ShowsServer";
import { ActionChip } from "@/components/ui/ActionChip";
import { Dialog } from "@/components/ui/Dialog";
import { useListedServers, useSavedServers, useServerReads } from "@/lib/listed-servers";
import { useServerRouter } from "@/lib/server-router";
import { useShowExited } from "@/lib/show-exited";
import { usePointerUI } from "@/lib/layout";

import { ExitedToggle } from "./ExitedGroup";
import { RailHeading, RailItem, useRailRows } from "./RailItem";
import { ServersGone } from "./ServersGone";
import { SessionListFailed } from "./SessionListFailed";
import { SessionSearchField } from "./SessionSearchField";
import styles from "./SessionSwitcher.module.css";
import { EXITED_PAGE_SIZE, type ExitedRead } from "./useExitedPage";
import { ExitedReader } from "./useMergedExited";

const NONE: SessionRecord[] = [];

// The session rail's rows, searched. Exited sessions page in from each server.
export function SessionSwitcher({ onClose }: { onClose: () => void }) {
  const router = useServerRouter();
  const pointer = usePointerUI();
  const saved = useSavedServers();
  const servers = useListedServers();
  const clock = useClientNow();
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const list = useRef<HTMLUListElement>(null);
  const listId = useId();

  const [showExited, setShowExited] = useShowExited();
  // A new query starts from the first page again.
  const [paged, setPaged] = useState({ query, limit: EXITED_PAGE_SIZE });
  if (paged.query !== query) setPaged({ query, limit: EXITED_PAGE_SIZE });
  const limit = paged.query === query ? paged.limit : EXITED_PAGE_SIZE;

  const rows = useMemo(
    () => servers.flatMap(({ tag, data }) => (data?.sessions.visible ?? []).map((session) => sessionRow(tag, session))),
    [servers],
  );
  const askKeys = useMemo(
    () => askSessionKeys(mergeAsks(servers.map(({ tag, data }) => ({ server: tag, asks: data?.sessions.pendingAsks?.items ?? [] })))),
    [servers],
  );

  // The count loads always; the Exited rows load when the group is shown.
  const [reads, publish] = useServerReads<ExitedRead>();
  const history = useMemo(() => {
    const parts = servers.flatMap(({ tag }) => {
      const read = reads.get(tag.key);
      return read ? [{ rows: read.items.map((session) => sessionRow(tag, session)), total: read.total }] : [];
    });
    return mergeExited(parts, limit);
  }, [servers, reads, limit]);

  const ranked = useMemo(() => rankRows(rows, askKeys, query), [rows, askKeys, query]);
  const all = useMemo(() => {
    const known = new Set(ranked.map((entry) => sessionRowKey(entry.item)));
    const older = history.rows
      .filter((row) => !known.has(sessionRowKey(row)))
      .map((item): RankedEntry<SessionRow> => ({ item, section: "exited", positions: [] }));
    return [...ranked, ...older];
  }, [ranked, history.rows]);
  // Exited entries come last, so `listed` leads `all`.
  const listed = useMemo(() => all.filter((entry) => entry.section !== "exited"), [all]);
  const exited = useMemo(() => (showExited ? all.slice(listed.length) : []), [all, listed, showExited]);
  const entries = showExited ? all : listed;

  // The previews follow the rows that show them: pinned and live.
  const previewed = useMemo(
    () => listed.filter((entry) => entry.section !== "needs").map((entry) => entry.item),
    [listed],
  );
  const { readers, railRow } = useRailRows(servers, previewed);

  // A server not heard from is not waited for.
  const heard = servers.filter((server) => !standingStale(server.standing));
  const exitedCount =
    ranked.filter((entry) => entry.section === "exited").length +
    servers.reduce((sum, { saved }) => sum + (reads.get(saved.key)?.count ?? 0), 0);
  // The heading stays until the count is known to be zero, so the toggle is never unmounted under the focus.
  const exitedUnknown = heard.some(({ saved }) => reads.get(saved.key)?.counting ?? true);
  const more = showExited && history.rows.length < history.total;
  const failed = servers.some((server) => server.data?.sessions.loadError);
  const gone = saved.length > 1 && rows.length === 0 && servers.every((server) => standingStale(server.standing));

  const selected = Math.min(active, Math.max(0, entries.length - 1));
  useEffect(() => {
    list.current?.querySelector<HTMLElement>('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" });
  }, [selected, entries]);

  function open({ server, session }: SessionRow) {
    onClose();
    router.push(sessionHref(session.id, server.ref));
  }

  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.nativeEvent.isComposing) return;
    switch (event.key) {
      case "ArrowDown":
      case "ArrowUp": {
        event.preventDefault();
        const next = stepSelection(selected, event.key === "ArrowDown" ? 1 : -1, entries.length);
        if (next !== null) setActive(next);
        break;
      }
      case "Home":
        if (!event.shiftKey && entries.length > 0 && event.ctrlKey) setActive(0);
        break;
      case "End":
        if (!event.shiftKey && entries.length > 0 && event.ctrlKey) setActive(entries.length - 1);
        break;
      case "Enter":
        event.preventDefault();
        if (entries[selected]) open(entries[selected].item);
        break;
    }
  }

  const optionId = (row: SessionRow) => `${listId}-${sessionRowKey(row)}`;

  const renderEntry = (entry: RankedEntry<SessionRow>, index: number) => {
    const { item, section } = entry;
    const { lamp, sub } = railRow(item, section);
    const heading = section !== "exited" && section !== entries[index - 1]?.section;
    return (
      <ServerScope key={sessionRowKey(item)} server={item.server.key} fallback={null}>
        <li role="presentation">
          {heading ? (
            <RailHeading
              as="div"
              label={SWITCHER_SECTION_LABELS[section]}
              count={listed.filter((other) => other.section === section).length}
              className={styles.heading}
            />
          ) : null}
          <RailItem
            session={item.session}
            lamp={lamp}
            section={section}
            now={serverTime(item.server, clock)}
            positions={entry.positions}
            sub={sub}
            className={styles.option}
            render={(row) => (
              <button
                {...row}
                type="button"
                role="option"
                id={optionId(item)}
                aria-selected={index === selected}
                tabIndex={-1}
                onMouseMove={() => setActive(index)}
                onClick={() => open(item)}
              />
            )}
          />
        </li>
      </ServerScope>
    );
  };

  const exitedHeading =
    exitedCount > 0 || exitedUnknown ? (
      <li role="presentation">
        <ExitedToggle
          label={exitedUnknown ? SWITCHER_SECTION_LABELS.exited : `${exitedCount} exited`}
          open={showExited}
          onToggle={() => setShowExited(!showExited)}
          className={styles.exitedToggle}
        />
      </li>
    ) : null;

  return (
    <ShowsServer shows={servers.length > 1}>
      <Dialog open onClose={onClose} title="Switch session" size="lg" flush pageEntry={false}>
        <div className={styles.search}>
          <SessionSearchField
            data-autofocus={pointer ? "" : undefined}
            role="combobox"
            aria-expanded="true"
            aria-controls={listId}
            aria-activedescendant={entries[selected] ? optionId(entries[selected].item) : undefined}
            aria-label="Search sessions"
            placeholder="Search sessions"
            value={query}
            onChange={(value) => {
              setQuery(value);
              setActive(0);
            }}
            onKeyDown={onKeyDown}
          />
        </div>
        <EachServer servers={servers}>{() => <SessionListFailed line className={styles.failed} />}</EachServer>
        {gone ? <ServersGone servers={servers} /> : null}
        <ul ref={list} id={listId} role="listbox" aria-label="Sessions" className={styles.list}>
          {listed.map((entry, index) => renderEntry(entry, index))}
          {exitedHeading}
          {exited.map((entry, index) => renderEntry(entry, listed.length + index))}
          {entries.length === 0 && !gone && !failed && (exitedUnknown || exitedCount === 0) ? (
            <li role="presentation" className={styles.empty}>
              {exitedUnknown ? "Searching…" : "No matching sessions"}
            </li>
          ) : null}
          {more ? (
            <li role="presentation" className={styles.moreRow}>
              <ActionChip icon="chevron-down" tabIndex={-1} onClick={() => setPaged({ query, limit: limit + EXITED_PAGE_SIZE })}>
                Show more
              </ActionChip>
            </li>
          ) : null}
        </ul>
      </Dialog>
      {readers}
      <EachServer servers={servers}>
        {() => (
          <ExitedReader
            query={query}
            countQuery={query}
            live={NONE}
            lead={NONE}
            enabled={showExited}
            limit={limit}
            publish={publish}
          />
        )}
      </EachServer>
    </ShowsServer>
  );
}
