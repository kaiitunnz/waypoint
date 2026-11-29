"use client";

import { useMemo, useState, type ReactNode } from "react";

import { useSessionModels } from "@waypoint/web-core/hooks/useSessionModels";
import { useWorkspaceGitStatus } from "@waypoint/web-core/hooks/useWorkspaceGitStatus";
import { backgroundCountText, backgroundTasks } from "@waypoint/web-core/session/backgroundTasks";
import { changesCountText } from "@waypoint/web-core/session/changesSummary";
import { isExitedSession } from "@waypoint/web-core/session/send";
import type { InspectorActionId, InspectorActions } from "@waypoint/web-core/session/inspectorActions";
import { sessionDetails } from "@waypoint/web-core/session/sessionDetails";
import { currentTodoEvent, readTodoEntries, summarizeTodos, todoCountText } from "@waypoint/web-core/todos";
import type { EventRecord, HeldMessage, SessionRecord } from "@waypoint/web-core/types";

import type { SessionFocus } from "@/components/composer/useSessionFocus";
import type { ScheduledMessages } from "@/components/session/attention/useQueueHandlers";
import { useSessionContext } from "@/components/session/SessionContext";
import { handleAuthFailure } from "@/lib/auth";
import { cx } from "@/lib/cx";
import { useShellData } from "@/lib/shell-data";

import { ActionsFoot, ActionTiles } from "./Actions";
import { BackgroundSection } from "./BackgroundSection";
import { ChangesSection } from "./ChangesSection";
import { DetailsSection } from "./DetailsSection";
import { FocusRow } from "./FocusRow";
import styles from "./Inspector.module.css";
import { LimitsSection } from "./LimitsSection";
import { QueueSection } from "./QueueSection";
import { TasksSection } from "./TasksSection";

export interface InspectorProps {
  // The pane keeps its actions at the foot; the sheet leads with them as tiles.
  surface: "pane" | "sheet";
  session: SessionRecord;
  events: EventRecord[];
  latestTodo: EventRecord | null;
  heldMessages: HeldMessage[];
  scheduled: ScheduledMessages;
  focus: SessionFocus;
  actions: InspectorActions;
  onAction: (id: InspectorActionId) => void;
  onSession: (session: SessionRecord) => void;
  // The sheet's transcript density control, where the conversation has one.
  density?: ReactNode;
}

type Summary = "tasks" | "changes" | "background";

export function Inspector({
  surface,
  session,
  events,
  latestTodo,
  heldMessages,
  scheduled,
  focus,
  actions,
  onAction,
  onSession,
  density,
}: InspectorProps) {
  const { host, token, sessionId } = useSessionContext();
  const { launchTargets, catalog } = useShellData();
  const sheet = surface === "sheet";
  const { modelOptions } = useSessionModels(host, token, session, handleAuthFailure);
  const changes = useWorkspaceGitStatus(host, token, sessionId, session.status);
  const progress = useMemo(() => summarizeTodos(readTodoEntries(currentTodoEvent(events, latestTodo))), [events, latestTodo]);
  const exited = isExitedSession(session);
  const background = useMemo(() => backgroundTasks(events, { exited }), [events, exited]);
  const hasBackground = background.running.length + background.finished.length > 0;
  const targetName = launchTargets.targets.find((target) => target.id === session.launch_target_id)?.name ?? null;
  const details = useMemo(
    () => sessionDetails(session, { catalog, launchTargetName: targetName, liveBranch: changes?.branch ?? null, modelOptions }),
    [session, catalog, targetName, changes?.branch, modelOptions],
  );
  const [open, setOpen] = useState<Summary | null>(null);

  const tasks = progress ? <TasksSection progress={progress} /> : null;
  const changed = changes ? <ChangesSection summary={changes} /> : null;
  const running = hasBackground ? <BackgroundSection tasks={background} /> : null;

  // On touch the three are one row of summaries; one opens at a time below it.
  const cells: { id: Summary; label: string; value: string; section: ReactNode }[] = [
    ...(progress ? [{ id: "tasks" as const, label: "Tasks", value: todoCountText(progress), section: tasks }] : []),
    ...(changes ? [{ id: "changes" as const, label: "Changes", value: changesCountText(changes.count), section: changed }] : []),
    ...(hasBackground ? [{ id: "background" as const, label: "Background", value: backgroundCountText(background), section: running }] : []),
  ];

  const focusRow = (
    <FocusRow on={focus.on} busy={focus.busy} onChange={(on) => void focus.set(on)} detail={sheet ? "Hold incoming messages" : undefined} />
  );
  // Details rarely changes, so it sits above the sections that grow.
  const detailsSection = <DetailsSection rows={details}>{sheet ? null : <div className={styles.paneFocus}>{focusRow}</div>}</DetailsSection>;

  return (
    <div className={cx(styles.root, sheet && styles.sheet)}>
      <div className={styles.body}>
        {sheet ? (
          <div className={styles.tiles}>
            <ActionTiles actions={actions} onAction={onAction} />
          </div>
        ) : null}
        <LimitsSection session={session} catalog={catalog} onSession={onSession} />
        {detailsSection}
        {sheet ? (
          cells.length > 0 ? (
            <>
              <div className={styles.cells} role="group" aria-label="Tasks, changes and background">
                {cells.map((cell) => (
                  <button
                    key={cell.id}
                    type="button"
                    className={styles.cell}
                    aria-expanded={open === cell.id}
                    onClick={() => setOpen(open === cell.id ? null : cell.id)}
                  >
                    <span className={styles.cellLabel}>{cell.label}</span>
                    <span className={styles.cellValue}>{cell.value}</span>
                  </button>
                ))}
              </div>
              {cells.find((cell) => cell.id === open)?.section}
            </>
          ) : null
        ) : (
          <>
            {tasks}
            {changed}
            {running}
          </>
        )}
        <QueueSection heldMessages={heldMessages} scheduled={scheduled} focus={focus.on} />
        {sheet ? <div className={styles.focus}>{focusRow}</div> : null}
        {sheet && density ? (
          <div className={styles.density}>
            <span>Transcript</span>
            {density}
          </div>
        ) : null}
      </div>
      <div className={styles.foot}>
        <ActionsFoot actions={actions} onAction={onAction} surface={surface} />
      </div>
    </div>
  );
}
