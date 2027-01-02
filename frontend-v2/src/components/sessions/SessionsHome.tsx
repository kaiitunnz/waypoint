"use client";

import { Fragment, useMemo, useRef, useState, type ReactNode } from "react";

import { useConversationPreviews } from "@waypoint/web-core/hooks/useConversationPreviews";
import { useClientNow } from "@waypoint/web-core/hooks/useServerNow";
import {
  askSessionKeys,
  mergeAsks,
  mergeSections,
  rowsByPin,
  rowsByRecency,
  searchRows,
  serverTime,
  sessionRow,
  sessionRowKey,
  standingStale,
  sumCounts,
  type SessionRow,
} from "@waypoint/web-core/merged";
import { agentModelLabel, lampWord, sessionLamp } from "@waypoint/web-core/sessionPresentation";

import type { LaunchRequest } from "@/components/launch/LaunchDialog";
import { ServerLauncher } from "@/components/launch/ServerLauncher";
import { EachServer } from "@/components/shell/EachServer";
import { ServerScope } from "@/components/shell/ServerScope";
import { ShowsServer } from "@/components/shell/ShowsServer";
import { EmptyState } from "@/components/ui/EmptyState";
import { List } from "@/components/ui/List";
import { SectionHeading } from "@/components/ui/SectionHeading";
import { cx } from "@/lib/cx";
import { usePhoneLayout } from "@/lib/layout";
import { useListedServers, useSavedServers } from "@/lib/listed-servers";
import { useDefaultServer } from "@/lib/server-connections";
import { useShowExited } from "@/lib/show-exited";

import { ExitedGroup } from "./ExitedGroup";
import { HomeHeader } from "./HomeHeader";
import { HomeServer, type HomeServerHandle } from "./HomeServer";
import { NeedsYouSection } from "./NeedsYouSection";
import { SearchResults } from "./SearchResults";
import { ServersGone } from "./ServersGone";
import { SessionListFailed } from "./SessionListFailed";
import { CompactRow, LiveTile, ResultRow } from "./SessionRows";
import styles from "./SessionsHome.module.css";
import { useSwitcher } from "./SwitcherProvider";
import { ListSessionMenu, useListDialogs } from "./useListDialogs";
import { useMergedActivities } from "./useMergedActivities";
import { useMergedExited } from "./useMergedExited";

const NOTHING = { all: 0, sessions: 0, inbox: 0, board: 0 };

export function SessionsHome() {
  const phone = usePhoneLayout();
  const saved = useSavedServers();
  const listed = useListedServers();
  const many = saved.length > 1;
  const clock = useClientNow(30_000);
  const switcher = useSwitcher();
  const { openDialog, dialogs } = useListDialogs();

  const [query, setQuery] = useState("");
  const [searchOpen, setSearchOpen] = useState(false);
  const [showExited, setShowExited] = useShowExited();
  const searching = query.trim() !== "";

  const rows = useMemo(
    () => listed.flatMap(({ tag, data }) => (data?.sessions.visible ?? []).map((session) => sessionRow(tag, session))),
    [listed],
  );
  const asks = useMemo(
    () => mergeAsks(listed.map(({ tag, data }) => ({ server: tag, asks: data?.sessions.pendingAsks?.items ?? [] }))),
    [listed],
  );
  const askKeys = useMemo(() => askSessionKeys(asks), [asks]);
  const sections = useMemo(() => mergeSections(rows, askKeys), [rows, askKeys]);
  const found = useMemo(() => searchRows(rows, query), [rows, query]);
  const previewed = useMemo(() => [...sections.pinned, ...sections.live], [sections.pinned, sections.live]);
  const [previews] = useConversationPreviews();
  const activities = useMergedActivities(listed, previewed, previews);
  // Exited history is paged from each server, per query; live and pinned sessions
  // arrive over the sockets.
  const exited = useMergedExited({
    servers: listed,
    query,
    live: searching ? found.rest : sections.exited,
    lead: searching ? found.lead : sections.pinnedExited,
    leadOrder: searching ? rowsByRecency : rowsByPin,
    enabled: searching || showExited,
  });
  const waiting = useMemo(() => sumCounts(listed.map((server) => server.data?.shell.waiting ?? NOTHING)), [listed]);

  // The parts of one server: the only one listed, else the one the app stands on.
  const fallback = useDefaultServer();
  const alone = listed.length === 1 && listed[0].standing !== "signed-out" ? listed[0] : null;
  const one = alone?.saved ?? fallback;
  const oneHost = saved.find((server) => server.saved.key === one?.key)?.tag.host ?? "";
  const homeServer = useRef<HomeServerHandle>(null);
  // A launch form moved to a server other than the one the home's parts are of.
  const [elsewhere, setElsewhere] = useState<{ server: string; request: LaunchRequest } | null>(null);
  // Presets are one server's, so a moved form starts on none chosen.
  const moveLaunch = (server: string, { mode }: LaunchRequest) => {
    const request: LaunchRequest = { mode, preset: { kind: "default" } };
    if (server === one?.key) {
      setElsewhere(null);
      homeServer.current?.launch(request);
    } else setElsewhere({ server, request });
  };
  const [stripSlot, setStripSlot] = useState<HTMLElement | null>(null);
  const [summariesSlot, setSummariesSlot] = useState<HTMLElement | null>(null);

  const catalogs = useMemo(() => new Map(listed.map((server) => [server.saved.key, server.data?.shell.catalog])), [listed]);
  const rowProps = (row: SessionRow) => {
    const lamp = sessionLamp(row.session, askKeys.has(sessionRowKey(row)));
    const agent = agentModelLabel(row.session, catalogs.get(row.server.key));
    return {
      session: row.session,
      lamp,
      word: lampWord(lamp, row.session.status),
      now: serverTime(row.server, clock),
      agent,
      menu: <ListSessionMenu session={row.session} subtitle={agent} openDialog={openDialog} />,
    };
  };
  const inServer = (row: SessionRow, children: ReactNode) => (
    <ServerScope key={sessionRowKey(row)} server={row.server.key} fallback={null}>
      {children}
    </ServerScope>
  );
  const cardGroup = (title: string, group: SessionRow[]) =>
    group.length > 0 ? (
      <section>
        <SectionHeading title={title} count={group.length} dense={phone} />
        <ul className={styles.tiles}>
          {group.map((row) => inServer(row, <LiveTile {...rowProps(row)} previews={previews} activity={activities.activityOf(row)} />))}
        </ul>
      </section>
    ) : null;

  // No list reads as empty while a server has yet to answer, or is not heard from.
  const answered = listed.every(
    (server) => server.data?.sessions.sessions != null && !(many && standingStale(server.standing)),
  );
  const bare = rows.length === 0 && waiting.all === 0 && exited.count === 0;
  const gone = many && bare && listed.every((server) => standingStale(server.standing));
  const empty = !searching && answered && bare;
  const loading = many && !searching && bare && listed.some((server) => server.standing === "loading");

  const results = searching ? (
    <SearchResults
      total={exited.total}
      rows={exited.rows.map((row) => inServer(row, <ResultRow {...rowProps(row)} />))}
      paging={exited.paging}
      phone={phone}
    />
  ) : null;

  // Several servers are deleted from one at a time, and only one that is there.
  const deletions = many
    ? listed
        .filter((server) => !standingStale(server.standing) && exited.countOf(server.saved.key) > 0)
        .map((server) => ({ id: server.saved.key, label: `Delete exited on ${server.saved.name}…` }))
    : listed.map((server) => ({ id: server.saved.key, label: "Delete exited…" }));

  const sectionsView = searching ? null : (
    <>
      <NeedsYouSection asks={asks} inbox={waiting.inbox} board={waiting.board} phone={phone} clock={clock} />
      <EachServer servers={listed}>{() => <SessionListFailed />}</EachServer>
      {cardGroup("Pinned", sections.pinned)}
      {cardGroup("Live", sections.live)}
      {exited.count > 0 ? (
        <ExitedGroup
          count={exited.count}
          short={phone}
          divided={phone}
          open={showExited}
          onToggle={() => setShowExited(!showExited)}
          deletions={deletions}
          onDelete={(server) => openDialog(server, { kind: "deleteExited" })}
          paging={exited.paging}
        >
          <div className={styles.inset}>
            <List>{exited.rows.map((row) => inServer(row, <CompactRow {...rowProps(row)} detailed={!phone} />))}</List>
          </div>
        </ExitedGroup>
      ) : null}
      {empty ? <EmptyState title="No sessions yet" detail="Start one with New." /> : null}
      {loading ? <p className={styles.status}>Loading sessions…</p> : null}
    </>
  );

  return (
    <ShowsServer shows={listed.length > 1}>
      <div className={cx(styles.home, !phone && styles.full)}>
        <div className={styles.main}>
          <HomeHeader
            phone={phone}
            query={query}
            onQuery={setQuery}
            searchOpen={searchOpen}
            onSearchOpen={setSearchOpen}
            onNew={() => homeServer.current?.launch({ mode: "new", preset: { kind: "default" } })}
            onTitle={switcher.open}
          />
          {phone ? <div ref={setStripSlot} className={styles.slot} /> : null}
          {searching ? <EachServer servers={listed}>{() => <SessionListFailed line className={styles.failed} />}</EachServer> : null}
          {results}
          {sectionsView}
          {gone ? <ServersGone servers={listed} /> : null}
          {phone && !searching ? <div ref={setSummariesSlot} className={styles.slot} /> : null}
        </div>
        {one ? (
          <ServerScope server={one.key} fallback={phone ? null : <aside className={styles.side} />}>
            <Fragment key={`${one.key} ${oneHost}`}>
              <HomeServer
                ref={homeServer}
                phone={phone}
                searching={searching}
                stripSlot={stripSlot}
                summariesSlot={summariesSlot}
                // The server button says it where its server is the one listed.
                named={many && !(listed.length === 1 && listed[0].saved.key === one.key)}
                onElsewhere={moveLaunch}
              />
            </Fragment>
          </ServerScope>
        ) : null}
        {elsewhere ? (
          <ServerLauncher
            key={elsewhere.server}
            server={elsewhere.server}
            request={elsewhere.request}
            onPickServer={(server) => moveLaunch(server, elsewhere.request)}
            onClose={() => setElsewhere(null)}
          />
        ) : null}
        {exited.readers}
        {activities.readers}
        {dialogs}
      </div>
    </ShowsServer>
  );
}
