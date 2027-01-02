"use client";

import Link from "next/link";
import { useLayoutEffect, useMemo, useRef, useState, type MouseEvent, type ReactNode } from "react";

import { useClientNow } from "@waypoint/web-core/hooks/useServerNow";
import { useLongPress } from "@waypoint/web-core/hooks/useLongPress";
import {
  askSessionKeys,
  mergeAsks,
  rankRows,
  rowsByPin,
  serverTime,
  sessionRow,
  sessionRowKey,
  type SessionRow,
} from "@waypoint/web-core/merged";
import { agentModelLabel, type SessionLamp } from "@waypoint/web-core/sessionPresentation";
import { sessionHref } from "@waypoint/web-core/shellNav";
import { SWITCHER_SECTION_LABELS, type SwitcherSection } from "@waypoint/web-core/switcher";
import type { SessionRecord } from "@waypoint/web-core/types";

import { ExitedGroup } from "@/components/sessions/ExitedGroup";
import { RailHeading, RailItem, useRailRows } from "@/components/sessions/RailItem";
import { SessionListFailed } from "@/components/sessions/SessionListFailed";
import { useSwitcher } from "@/components/sessions/SwitcherProvider";
import { ListSessionMenu, type OpenDialog } from "@/components/sessions/useListDialogs";
import { useMergedExited } from "@/components/sessions/useMergedExited";
import { EachServer } from "@/components/shell/EachServer";
import { ServerScope } from "@/components/shell/ServerScope";
import { ShowsServer, useShowsServer } from "@/components/shell/ShowsServer";
import { Icon } from "@/components/ui/Icon";
import { IconButton } from "@/components/ui/IconButton";
import { usePointerUI } from "@/lib/layout";
import { useListedServers } from "@/lib/listed-servers";
import { useShowExited } from "@/lib/show-exited";
import { cx } from "@/lib/cx";
import { useShellData } from "@/lib/shell-data";

import { NewSessionButton } from "./newSession/NewSessionButton";
import { PanelButton, type PanelControl } from "./PanelButton";
import styles from "./SessionRail.module.css";

const SECTIONS: SwitcherSection[] = ["needs", "pinned", "live"];

// The rail mounts again on every session switch; this is where it was scrolled to, by the servers
// it listed.
const scrollTops = new Map<string, number>();

// What a list's rows do to their sessions: dialogs the screen holds, and word of a change.
export interface RailActions {
  openDialog: OpenDialog;
  onUpdated: (server: string, session: SessionRecord) => void;
}

interface RailRowProps extends RailActions {
  row: SessionRow;
  current: boolean;
  now: number;
  lamp: SessionLamp;
  section: SwitcherSection;
  // The second line, or null for a one-line row.
  sub: ReactNode;
  menuOpen: boolean;
  onMenuOpen: (open: boolean) => void;
  onNavigate?: () => void;
}

// Drawn in its server's scope.
function RailRow({ row, current, now, lamp, section, sub, menuOpen, onMenuOpen, openDialog, onUpdated, onNavigate }: RailRowProps) {
  const pointer = usePointerUI();
  const { serverRef, catalog } = useShellData();
  const showsServer = useShowsServer();
  const { session } = row;
  const press = useLongPress(() => onMenuOpen(true));
  const onContextMenu = (event: MouseEvent) => {
    press.onContextMenu(event);
    // Android also fires this for a long press, which opens the menu itself.
    if (!pointer) return;
    event.preventDefault();
    onMenuOpen(true);
  };
  return (
    <li className={cx(styles.row, sub === null && !showsServer && styles.single)}>
      <RailItem
        session={session}
        lamp={lamp}
        section={section}
        now={now}
        sub={sub}
        className={cx(styles.item, current && styles.on)}
        timeClassName={styles.time}
        render={(link) => (
          <Link
            {...press}
            {...link}
            onContextMenu={onContextMenu}
            draggable={pointer ? undefined : false}
            href={sessionHref(session.id, serverRef)}
            onNavigate={onNavigate}
            aria-current={current ? "page" : undefined}
          />
        )}
      />
      <span className={styles.actions}>
        <ListSessionMenu
          session={session}
          subtitle={agentModelLabel(session, catalog)}
          openDialog={openDialog}
          onUpdated={onUpdated}
          open={menuOpen}
          onOpenChange={onMenuOpen}
        />
      </span>
    </li>
  );
}

interface SessionRailProps extends RailActions {
  currentId: string;
  control: PanelControl;
  onNewSession: () => void;
  // For the rail drawn as a drawer: a session picked in it.
  onPick?: (anotherSession: boolean) => void;
}

export function SessionRail({ currentId, openDialog, onUpdated, control, onNewSession, onPick }: SessionRailProps) {
  const listed = useListedServers();
  // The server of the open session.
  const { key: server } = useShellData();
  const switcher = useSwitcher();
  const clock = useClientNow();
  const [showExited, setShowExited] = useShowExited();
  const scroller = useRef<HTMLDivElement>(null);
  const place = listed.map(({ saved }) => saved.key).join(" ");
  useLayoutEffect(() => {
    if (scroller.current) scroller.current.scrollTop = scrollTops.get(place) ?? 0;
  }, [place]);

  const rows = useMemo(
    () => listed.flatMap(({ tag, data }) => (data?.sessions.visible ?? []).map((session) => sessionRow(tag, session))),
    [listed],
  );
  const askKeys = useMemo(
    () => askSessionKeys(mergeAsks(listed.map(({ tag, data }) => ({ server: tag, asks: data?.sessions.pendingAsks?.items ?? [] })))),
    [listed],
  );
  const grouped = useMemo(() => {
    const groups: Record<SwitcherSection, SessionRow[]> = { needs: [], pinned: [], live: [], exited: [] };
    for (const entry of rankRows(rows, askKeys, "")) groups[entry.section].push(entry.item);
    return groups;
  }, [rows, askKeys]);
  const { pinned, live, exited } = grouped;
  // Pinned exited sessions head the Exited group; the rest merge with the history.
  const pinnedExited = useMemo(() => exited.filter((row) => row.session.pinned_at), [exited]);
  const unpinnedExited = useMemo(() => exited.filter((row) => !row.session.pinned_at), [exited]);

  // The previews follow the rows that show them: pinned and live, not the exited.
  const previewed = useMemo(() => [...pinned, ...live], [pinned, live]);
  const { readers, railRow } = useRailRows(listed, previewed);
  const older = useMergedExited({
    servers: listed,
    query: "",
    live: unpinnedExited,
    lead: pinnedExited,
    leadOrder: rowsByPin,
    enabled: showExited,
    remember: true,
  });

  // The session whose menu is open, held here so a row that changes section keeps it.
  const [menuFor, setMenuFor] = useState<string | null>(null);
  const drawn = [...SECTIONS.flatMap((section) => grouped[section]), ...(showExited ? older.rows : [])];
  if (menuFor !== null && !drawn.some((row) => sessionRowKey(row) === menuFor)) setMenuFor(null);

  const row = (item: SessionRow, section: SwitcherSection) => {
    const { lamp, sub } = railRow(item, section);
    const key = sessionRowKey(item);
    const current = item.server.key === server && item.session.id === currentId;
    return (
      <ServerScope key={key} server={item.server.key} fallback={null}>
        <RailRow
          row={item}
          current={current}
          now={serverTime(item.server, clock)}
          lamp={lamp}
          section={section}
          sub={sub}
          menuOpen={menuFor === key}
          onMenuOpen={(open) => setMenuFor(open ? key : null)}
          openDialog={openDialog}
          onUpdated={onUpdated}
          onNavigate={onPick && (() => onPick(!current))}
        />
      </ServerScope>
    );
  };

  return (
    <ShowsServer shows={listed.length > 1}>
      <aside className={styles.rail} aria-label="Sessions">
        <div className={styles.top}>
          <PanelButton panel="rail" control={control} />
          <h2 className={styles.heading}>Sessions</h2>
          <IconButton label="Search sessions" size="sm" onClick={switcher.open}>
            <Icon name="search" size={18} />
          </IconButton>
          <NewSessionButton onNewSession={onNewSession} />
        </div>
        <div ref={scroller} className={styles.scroll} onScroll={(event) => scrollTops.set(place, event.currentTarget.scrollTop)}>
          <EachServer servers={listed}>{() => <SessionListFailed line className={styles.failed} />}</EachServer>
          {SECTIONS.map((section) => {
            const items = grouped[section];
            if (items.length === 0) return null;
            return (
              <section key={section}>
                <RailHeading
                  as="h3"
                  label={SWITCHER_SECTION_LABELS[section]}
                  count={items.length}
                  className={styles.sectionHead}
                />
                <ul className={styles.list}>{items.map((item) => row(item, section))}</ul>
              </section>
            );
          })}
          {older.count > 0 ? (
            <ExitedGroup
              count={older.count}
              short
              open={showExited}
              onToggle={() => setShowExited(!showExited)}
              paging={older.paging}
            >
              <ul className={styles.list}>{older.rows.map((item) => row(item, "exited"))}</ul>
            </ExitedGroup>
          ) : null}
        </div>
        {readers}
        {older.readers}
      </aside>
    </ShowsServer>
  );
}
