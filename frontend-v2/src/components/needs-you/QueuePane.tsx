"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import { batchDeleteInboxItems, deleteInboxItem, deleteResolvedInboxItems } from "@waypoint/web-core/api";
import { humaniseBackend } from "@waypoint/web-core/backends";
import { errorSentence } from "@waypoint/web-core/errors";
import { useClientNow } from "@waypoint/web-core/hooks/useServerNow";
import { useSelection } from "@waypoint/web-core/hooks/useSelection";
import type { InboxStatusFilter } from "@waypoint/web-core/inbox";
import { serverTime, standingStale, sumCounts, type MergedEntry } from "@waypoint/web-core/merged";
import type { SourceFilter } from "@waypoint/web-core/needsYou";
import { formatSessionTime } from "@waypoint/web-core/sessionPresentation";

import { HostSwitcher } from "@/components/hosts/HostSwitcher";
import { useAskLocks } from "@/components/sessions/AskLocks";
import { ServersGone } from "@/components/sessions/ServersGone";
import { useAskSessions } from "@/components/sessions/useAskSessions";
import { ServerScope } from "@/components/shell/ServerScope";
import { ShowsServer } from "@/components/shell/ShowsServer";
import { ActionChip } from "@/components/ui/ActionChip";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { EmptyState } from "@/components/ui/EmptyState";
import { SearchInput } from "@/components/ui/Field";
import { Icon } from "@/components/ui/Icon";
import { IconButton } from "@/components/ui/IconButton";
import { LoadFailed } from "@/components/ui/LoadFailed";
import { MenuButton } from "@/components/ui/MenuButton";
import { SegmentedControl } from "@/components/ui/SegmentedControl";
import { setServerListed, useAuth } from "@/lib/auth";
import { cx } from "@/lib/cx";
import { useListedServers, useSavedServers } from "@/lib/listed-servers";
import { useShellData } from "@/lib/shell-data";

import { CheckMark } from "./CheckMark";
import { entryView } from "./entryView";
import { useNeedsYou } from "./NeedsYouContext";
import { QueueCard } from "./QueueCard";
import type { QueueItemProps } from "./QueueItemShell";
import { QueueRow } from "./QueueRow";
import { useAnsweredFocus } from "./useAnsweredFocus";
import { useMergedQueue } from "./useMergedQueue";
import styles from "./QueuePane.module.css";

const SOURCES: { value: SourceFilter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "sessions", label: "Sessions" },
  { value: "inbox", label: "Inbox" },
  { value: "board", label: "Board" },
];

const STATUSES: { value: InboxStatusFilter; label: string }[] = [
  { value: "open", label: "Open" },
  { value: "resolved", label: "Resolved" },
  { value: "all", label: "All" },
];

const NO_ENTRIES: MergedEntry[] = [];
const NOTHING = { all: 0, sessions: 0, inbox: 0, board: 0 };

// `keys` name rows of the queue; `server`, where given, is the one whose resolved items go.
type Deletion = { kind: "one"; keys: string[] } | { kind: "selected"; keys: string[] } | { kind: "resolved"; server: string };

const CONFIRM: Record<Deletion["kind"], (count: number, place: string) => { title: string; detail: string; confirm: string }> = {
  one: () => ({ title: "Delete inbox item?", detail: "This cannot be undone.", confirm: "Delete" }),
  selected: (count) => ({
    title: `Delete ${count} inbox item${count > 1 ? "s" : ""}?`,
    detail: "This cannot be undone.",
    confirm: "Delete",
  }),
  resolved: (_, place) => ({
    title: `Delete every resolved item${place}?`,
    detail: "Including any hidden by the current search. This cannot be undone.",
    confirm: "Delete resolved",
  }),
};

interface EntryRowProps extends Omit<QueueItemProps, "view" | "time"> {
  columns: boolean;
  selected: boolean;
  now: number;
}

// One entry, drawn in its server's scope.
function EntryRow({ columns, selected, now, ...props }: EntryRowProps) {
  const { catalog } = useShellData();
  const askSession = useAskSessions();
  const view = entryView(props.entry, (backend) => humaniseBackend(backend, catalog), askSession);
  const common = { ...props, view, time: formatSessionTime(props.entry.time, now) };
  return columns ? <QueueRow {...common} selected={selected} /> : <QueueCard {...common} now={now} />;
}

export function QueuePane() {
  const saved = useSavedServers();
  const listed = useListedServers();
  const { hidden } = useAuth();
  const many = saved.length > 1;
  const { columns, selected, selectedServer, leave } = useNeedsYou();
  const clock = useClientNow(30_000);

  const [status, setStatus] = useState<InboxStatusFilter>("open");
  const [source, setSource] = useState<SourceFilter>("all");
  const [q, setQ] = useState("");
  const [searchOpen, setSearchOpen] = useState(false);
  const [showToday, setShowToday] = useState(false);
  const [deletion, setDeletion] = useState<Deletion | null>(null);
  const searchField = useRef<HTMLInputElement>(null);
  const { readers, parts, entries, todayEntries } = useMergedQueue(listed, status, source, q);
  const locks = useAskLocks();
  const rowKeys = useMemo(() => entries.map((entry) => entry.key), [entries]);
  const { queueRef, listRef } = useAnsweredFocus(rowKeys, columns, locks);

  // With one server kept, its lists read as it left them.
  const stale = (server: (typeof listed)[number]) => many && standingStale(server.standing);
  const heard = listed.filter((server) => !stale(server));
  const heardKeys = new Set(heard.map((server) => server.saved.key));
  const readHeard = parts.filter((part) => heardKeys.has(part.server.saved.key));

  // Select-all and bulk delete act on the rows shown, never on a hidden item.
  const shownToday = showToday ? todayEntries : NO_ENTRIES;
  const deletable = [...entries, ...shownToday].filter((row) => row.entry.source === "inbox" && heardKeys.has(row.server.key));
  const selectableKeys = deletable.map((row) => row.key).join("\n");
  const selectable = useMemo(() => (selectableKeys ? selectableKeys.split("\n") : []), [selectableKeys]);
  const selection = useSelection(selectable);
  const { exit: exitSelect } = selection;
  useEffect(() => {
    exitSelect();
  }, [status, source, q, exitSelect]);

  useEffect(() => {
    if (searchOpen) searchField.current?.focus();
  }, [searchOpen]);

  const closeSearch = () => {
    setQ("");
    setSearchOpen(false);
  };

  // The items deleted leave their server's lists; the open one is left.
  function drop(server: string, gone: Set<string>) {
    const part = parts.find((held) => held.server.saved.key === server);
    part?.read.list.remove(gone);
    part?.read.resolved.remove(gone);
    const named = part?.server.tag.ref;
    if (selected && gone.has(selected) && (selectedServer === null || selectedServer === named)) leave();
  }

  async function deleteOn(server: string, ids: string[] | "resolved", one: boolean) {
    const part = parts.find((held) => held.server.saved.key === server);
    if (!part?.server.data) return;
    const { host } = part.server.tag;
    const { token } = part.server.data.shell;
    if (ids === "resolved") drop(server, new Set(await deleteResolvedInboxItems(host, token)));
    else if (one) {
      await deleteInboxItem(host, token, ids[0]);
      drop(server, new Set(ids));
    } else drop(server, new Set(await batchDeleteInboxItems(host, token, ids)));
  }

  async function confirmDeletion(target: Deletion) {
    if (target.kind === "resolved") {
      await deleteOn(target.server, "resolved", false);
      exitSelect();
      return;
    }
    const rows = new Map([...entries, ...todayEntries].map((row) => [row.key, row]));
    const byServer = new Map<string, string[]>();
    for (const key of target.keys) {
      const row = rows.get(key);
      if (row?.entry.source !== "inbox") continue;
      byServer.set(row.server.key, [...(byServer.get(row.server.key) ?? []), row.entry.item.id]);
    }
    // One server's failure leaves the others' deletions standing, and is said with its name.
    const failures: string[] = [];
    for (const [server, ids] of byServer) {
      try {
        await deleteOn(server, ids, target.kind === "one");
      } catch (error) {
        if (!many) throw error;
        const name = parts.find((part) => part.server.saved.key === server)?.server.saved.name ?? server;
        failures.push(`${name}: ${errorSentence(error, "Something went wrong")}`);
      }
    }
    if (failures.length > 0) throw new Error(failures.join(" "));
    if (target.kind === "selected") exitSelect();
  }

  const row = (merged: MergedEntry) => {
    const { server, entry, key } = merged;
    return (
      <ServerScope key={key} server={server.key} fallback={null}>
        <EntryRow
          entry={entry}
          columns={columns}
          selected={selected === entry.routeId && (selectedServer === null || selectedServer === server.ref)}
          now={serverTime(server, clock)}
          selecting={selection.selecting}
          checked={selection.selected.has(key)}
          onToggle={() => selection.toggle(key)}
          onDelete={() => setDeletion({ kind: "one", keys: [key] })}
        />
      </ServerScope>
    );
  };

  const counts = sumCounts(listed.map((server) => server.data?.shell.waiting ?? NOTHING));
  const everywhere = sumCounts(saved.map((server) => server.data?.shell.waiting ?? NOTHING));
  // A server is awaited until its items, asks and gates have arrived.
  const pending = heard.some((server) => {
    const read = parts.find((part) => part.server.saved.key === server.saved.key)?.read;
    return !read || (read.list.loading && !read.list.loaded) || (read.awaiting && entries.length === 0);
  });
  const failed = readHeard.filter(({ read }) => !read.list.loaded && !read.list.loading && read.list.error !== null);
  const boardFailed = readHeard.filter(({ read }) => read.boardFailed);
  const pages = readHeard.filter(({ read }) => read.list.hasMore && read.list.loaded && (source === "all" || source === "inbox"));
  const loadingMore = pages.some(({ read }) => read.list.loading);
  const empty =
    entries.length === 0 &&
    !pending &&
    heard.length === listed.length &&
    readHeard.every(({ read }) => read.list.loaded && !read.awaiting) &&
    boardFailed.length === 0 &&
    pages.length === 0;
  const gone = many && heard.length === 0 && entries.length === 0 && todayEntries.length === 0;
  // What waits on the servers the lists leave out.
  const leftOut =
    status === "open"
      ? saved.flatMap((server) => {
          const count = hidden.includes(server.saved.key) ? (server.data?.shell.waiting[source] ?? 0) : 0;
          return count > 0 ? [{ key: server.saved.key, name: server.saved.name, count }] : [];
        })
      : [];
  const on = (name: string) => (listed.length > 1 ? ` of ${name}` : "");
  const resolvedMenu = many
    ? heard.map((server) => ({ id: server.saved.key, label: `Delete resolved on ${server.saved.name}…` }))
    : heard.map((server) => ({ id: server.saved.key, label: "Delete resolved…" }));
  const asked = deletion?.kind === "resolved" && many ? ` on ${saved.find((server) => server.saved.key === deletion.server)?.saved.name}` : "";
  const confirm = deletion ? CONFIRM[deletion.kind](deletion.kind === "resolved" ? 0 : deletion.keys.length, asked) : null;

  const statuses = <SegmentedControl label="Status" size="sm" value={status} onChange={setStatus} segments={STATUSES} />;

  return (
    <ShowsServer shows={listed.length > 1}>
      <div className={cx(styles.pane, columns && styles.columns)}>
        <header className={styles.head}>
          <h1 className={styles.title}>Needs you</h1>
          <Badge count={everywhere.all} className={styles.badge} />
          <span className={styles.grow} />
          <IconButton
            label={searchOpen ? "Close search" : "Search"}
            size={columns ? "sm" : "md"}
            aria-pressed={searchOpen}
            onClick={() => (searchOpen ? closeSearch() : setSearchOpen(true))}
          >
            <Icon name={searchOpen ? "close" : "search"} size={columns ? 18 : 21} />
          </IconButton>
          <Button
            variant="text"
            size="sm"
            className={styles.select}
            aria-pressed={selection.selecting}
            disabled={!selection.selecting && selectable.length === 0}
            onClick={() => (selection.selecting ? exitSelect() : selection.start())}
          >
            {selection.selecting ? "Done" : "Select"}
          </Button>
          {resolvedMenu.length > 0 ? (
            <MenuButton
              label="Queue actions"
              title="Inbox"
              size={columns ? "sm" : "md"}
              items={resolvedMenu.map((item) => ({ ...item, tone: "danger" as const }))}
              onSelect={(server) => setDeletion({ kind: "resolved", server })}
            />
          ) : null}
        </header>
        <div className={styles.filters}>
          <div className={styles.sources}>
            <SegmentedControl
              label="Source"
              size="sm"
              value={source}
              onChange={setSource}
              segments={SOURCES.map(({ value, label }) => ({
                value,
                label,
                count: status === "open" ? counts[value] : undefined,
              }))}
            />
          </div>
          {many ? (
            <div className={styles.servers}>
              {statuses}
              <HostSwitcher lists />
            </div>
          ) : (
            statuses
          )}
        </div>
        {searchOpen ? (
          <div className={styles.search}>
            <SearchInput
              ref={searchField}
              value={q}
              aria-label="Search"
              placeholder="Search"
              onChange={(event) => setQ(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Escape") closeSearch();
              }}
            />
          </div>
        ) : null}

        <div ref={queueRef} tabIndex={-1} className={cx(styles.scroll, selection.selecting && styles.selecting)}>
          {failed.map(({ server, read }) => (
            <LoadFailed
              key={server.saved.key}
              line
              className={styles.failed}
              title={`Couldn't load the inbox${on(server.saved.name)}`}
              error={read.list.error}
              onRetry={read.list.retry}
            />
          ))}
          {boardFailed.map(({ server, read }) => (
            <LoadFailed
              key={server.saved.key}
              line
              className={styles.failed}
              title={`Couldn't load board gates${on(server.saved.name)}`}
              onRetry={read.retryGates}
            />
          ))}
          <ul ref={listRef} className={styles.list}>
            {entries.map(row)}
          </ul>
          {pending ? (
            <ul className={styles.skeleton} aria-label="Loading">
              {Array.from({ length: entries.length ? 2 : 6 }, (_, index) => (
                <li key={index} aria-hidden="true">
                  <span />
                  <span />
                </li>
              ))}
            </ul>
          ) : null}
          {empty && leftOut.length === 0 ? (
            <EmptyState title={status === "open" && !q.trim() ? "Nothing needs you" : "Nothing here"} />
          ) : null}
          {gone ? <ServersGone servers={listed} /> : null}
          {pages.length > 0 ? (
            <div className={styles.more}>
              <ActionChip disabled={loadingMore} onClick={() => pages.forEach(({ read }) => read.list.loadMore())}>
                {loadingMore ? "Loading…" : "Load more"}
              </ActionChip>
            </div>
          ) : null}
          {todayEntries.length > 0 ? (
            <section className={styles.today}>
              <button type="button" className={styles.todayHead} aria-expanded={showToday} onClick={() => setShowToday(!showToday)}>
                <span>Resolved today</span>
                <span className={styles.todayCount}>
                  {todayEntries.length}
                  {readHeard.some(({ read }) => read.todayMore) ? "+" : ""}
                </span>
                <span className={cx(styles.chevron, showToday && styles.chevronOpen)}>
                  <Icon name="chevron-right" size={16} strokeWidth={2} />
                </span>
              </button>
              {showToday ? <ul className={styles.list}>{todayEntries.map(row)}</ul> : null}
            </section>
          ) : null}
          {leftOut.length > 0 ? (
            <div className={styles.more}>
              {leftOut.map((server) => (
                <ActionChip key={server.key} onClick={() => setServerListed(server.key, true)}>
                  {server.count} more on {server.name}
                </ActionChip>
              ))}
            </div>
          ) : null}
        </div>

        {selection.selecting ? (
          <div className={styles.bulk} role="toolbar" aria-label="Bulk actions">
            <button
              type="button"
              role="checkbox"
              aria-checked={selection.allState === "all" ? true : selection.allState === "some" ? "mixed" : false}
              aria-label="Select all"
              className={styles.selectAll}
              disabled={selectable.length === 0}
              onClick={selection.toggleAll}
            >
              <CheckMark checked={selection.allState === "all"} mixed={selection.allState === "some"} />
            </button>
            <span className={styles.bulkCount}>{selection.selected.size} selected</span>
            <span className={styles.grow} />
            <Button
              variant="danger"
              size="sm"
              disabled={selection.selected.size === 0}
              onClick={() => setDeletion({ kind: "selected", keys: [...selection.selected] })}
            >
              Delete
            </Button>
            <Button variant="text" size="sm" onClick={exitSelect}>
              Cancel
            </Button>
          </div>
        ) : null}

        <ConfirmDialog
          open={deletion !== null}
          title={confirm?.title ?? ""}
          detail={confirm?.detail ?? ""}
          confirmLabel={confirm?.confirm ?? ""}
          onClose={() => setDeletion(null)}
          onConfirm={async () => {
            if (deletion) await confirmDeletion(deletion);
          }}
        />
      </div>
      {readers}
    </ShowsServer>
  );
}
