"use client";

import { useCallback, useImperativeHandle, useMemo, useState, type Ref } from "react";
import { createPortal } from "react-dom";

import { useBoardSummary } from "@waypoint/web-core/hooks/useBoardSummary";
import { useLaunchContext } from "@waypoint/web-core/hooks/useLaunchContext";
import { useScheduleTargetSessions } from "@waypoint/web-core/hooks/useScheduleTargetSessions";
import { useServerNow } from "@waypoint/web-core/hooks/useServerNow";
import { useUsageSummary } from "@waypoint/web-core/hooks/useUsageSummary";
import { seedRecentCwdsFromHistory } from "@waypoint/web-core/launch/folders";
import type { SessionRecord } from "@waypoint/web-core/types";
import { summarizeScheduled } from "@waypoint/web-core/usageSummary";

import { LaunchDialog, type LaunchRequest } from "@/components/launch/LaunchDialog";
import { StartFromPreset } from "@/components/launch/StartFromPreset";
import { ScheduledSheet } from "@/components/scheduled/ScheduledSheet";
import { switchServer, useAuth } from "@/lib/auth";
import { useSessionsData, useShellData } from "@/lib/shell-data";

import styles from "./SessionsHome.module.css";
import { BoardSummaryCard, LimitsReadout, LimitsStrip, ScheduledSummaryList } from "./Summaries";

const NO_SESSIONS: SessionRecord[] = [];

export interface HomeServerHandle {
  launch: (request: LaunchRequest) => void;
}

interface HomeServerProps {
  ref: Ref<HomeServerHandle>;
  phone: boolean;
  searching: boolean;
  // Where a phone's strip and summaries go, among the lists.
  stripSlot: HTMLElement | null;
  summariesSlot: HTMLElement | null;
  // Whether the parts say which server they are of.
  named: boolean;
  // The launch form was moved to another server.
  onElsewhere: (server: string, request: LaunchRequest) => void;
}

// What the home shows of one server: presets, limits, scheduled launches, the board and the launch
// form, in that server's scope.
export function HomeServer({ ref, phone, searching, stripSlot, summariesSlot, named, onElsewhere }: HomeServerProps) {
  const { key, host, token, saved, launchTargets, catalog } = useShellData();
  const feed = useSessionsData();
  const now = useServerNow(30_000);
  const usage = useUsageSummary(host, token);
  const board = useBoardSummary(host, token, feed.boardRevision);
  const launch = useLaunchContext(host, token, launchTargets.targets, launchTargets.activeTargetId);
  const [launchRequest, setLaunchRequest] = useState<LaunchRequest | null>(null);
  const [scheduledOpen, setScheduledOpen] = useState(false);
  const { refresh: refreshLaunch } = launch;
  const { sessions: knownSessions, schedules: knownSchedules } = feed;
  const openLaunch = useCallback(
    (request: LaunchRequest) => {
      // Folders the server knows join the recent folders.
      if (knownSessions) seedRecentCwdsFromHistory(host, knownSessions, knownSchedules);
      setLaunchRequest(request);
      // Presets may have changed in another tab or client.
      void refreshLaunch();
    },
    [host, knownSessions, knownSchedules, refreshLaunch],
  );
  useImperativeHandle(ref, () => ({ launch: openLaunch }), [openLaunch]);

  const titleSessions = useScheduleTargetSessions(host, token, feed.sessions ?? NO_SESSIONS, feed.messageSchedules);
  const titleById = useMemo(() => new Map(titleSessions.map((session) => [session.id, session.title])), [titleSessions]);
  const scheduled = useMemo(
    () => summarizeScheduled(feed.schedules, feed.messageSchedules, titleById, 3, now),
    [feed.schedules, feed.messageSchedules, titleById, now],
  );
  const openScheduled = () => setScheduledOpen(true);

  const name = named ? <p className={styles.on}>On {saved.name}</p> : null;
  // The pages linked from here show the tab's server, which moves to this one with the press.
  const { current } = useAuth();
  const onLeave = current && current.key !== key ? () => switchServer(key) : undefined;
  const summarized = scheduled.total > 0 || !(board === null || (board.kind === "channels" && board.summary.channels === 0));

  return (
    <>
      {phone && stripSlot ? createPortal(<LimitsStrip usage={usage} now={now} catalog={catalog} heading={name} onLeave={onLeave} />, stripSlot) : null}
      {phone && !searching && summariesSlot
        ? createPortal(
            <div className={styles.summaries}>
              {summarized ? name : null}
              <ScheduledSummaryList summary={scheduled} now={now} onOpen={openScheduled} />
              <BoardSummaryCard summary={board} now={now} hideEmpty onLeave={onLeave} />
            </div>,
            summariesSlot,
          )
        : null}
      {phone ? null : (
        <aside className={styles.side} aria-label="Limits and summaries">
          <div className={styles.sideInner}>
            {name}
            {launch.ready ? (
              <StartFromPreset
                presets={launch.presets}
                defaultPresetId={launch.defaultPresetId}
                catalog={launch.catalog}
                onOpen={openLaunch}
              />
            ) : null}
            <LimitsReadout usage={usage} now={now} catalog={catalog} onLeave={onLeave} />
            <ScheduledSummaryList summary={scheduled} now={now} onOpen={openScheduled} />
            <BoardSummaryCard summary={board} now={now} onLeave={onLeave} />
          </div>
        </aside>
      )}

      <LaunchDialog
        request={launchRequest}
        launch={launch}
        onClose={() => setLaunchRequest(null)}
        onPickServer={(server) => {
          if (server === key || !launchRequest) return;
          setLaunchRequest(null);
          onElsewhere(server, launchRequest);
        }}
      />
      {scheduledOpen ? (
        <ScheduledSheet
          onClose={() => setScheduledOpen(false)}
          schedules={feed.schedules}
          messages={feed.messageSchedules}
          titleById={titleById}
          catalog={catalog}
          now={now}
        />
      ) : null}
    </>
  );
}
