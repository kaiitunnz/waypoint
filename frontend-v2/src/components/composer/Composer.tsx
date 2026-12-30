"use client";

import { useRouter } from "next/navigation";
import { useCallback, useMemo, useRef, type KeyboardEvent } from "react";

import { fidelityFor, supportsAttachments, supportsShellCommands, type BackendCatalog } from "@waypoint/web-core/backends";
import type { OptimisticSends } from "@waypoint/web-core/hooks/useOptimisticSends";
import { useTaskDismissal } from "@waypoint/web-core/hooks/useTaskDismissal";
import { isModifiedEnterShortcut } from "@waypoint/web-core/keyboard";
import type { ComposerHandoff } from "@waypoint/web-core/session/composerHandoff";
import { isSummarizing } from "@waypoint/web-core/session/fork";
import type { ScreenChrome } from "@waypoint/web-core/session/screenChrome";
import { canInterrupt, composerAvailability, isExitedSession } from "@waypoint/web-core/session/send";
import { currentTodoEvent, readTodoEntries, summarizeTodos } from "@waypoint/web-core/todos";
import type { EventRecord, SessionRecord } from "@waypoint/web-core/types";

import { usePointerUI } from "@/lib/layout";
import { useShellData } from "@/lib/shell-data";
import { useFailureToast } from "@/lib/useFailureToast";

import styles from "./Composer.module.css";
import { ComposerDialogs, ComposerInput, ComposerMenus, ComposerTray, useComposerField } from "./ComposerField";
import { FocusPill } from "./FocusPill";
import { PlusMenu, type PlusAction } from "./PlusMenu";
import { SendButton, SendControl, StopButton } from "./SendControl";
import { SendError } from "./SendError";
import { TasksControl } from "./TasksControl";
import { TuneControl } from "./TuneControl";
import { UsageControl } from "./UsageControl";
import { useComposerSend } from "./useComposerSend";
import { useComposerSizing } from "./useComposerSizing";
import { useComposerTuning } from "./useComposerTuning";
import { useSessionFocus } from "./useSessionFocus";

interface ComposerProps {
  sessionId: string;
  // Null while the session loads.
  session: SessionRecord | null;
  catalog: BackendCatalog;
  agentName: string;
  chrome: ScreenChrome;
  handoff?: ComposerHandoff;
  events: EventRecord[];
  latestTodo: EventRecord | null;
  onSession: (session: SessionRecord) => void;
  // The conversation, where a file dropped anywhere attaches.
  dropRoot: HTMLElement | null;
  filesOpen: boolean;
  onFilesOpenChange: (open: boolean) => void;
  scheduleOpen: boolean;
  onScheduleOpenChange: (open: boolean) => void;
  onPending: OptimisticSends["add"];
  onScheduled: () => void;
}

export function Composer({
  sessionId,
  session,
  catalog,
  agentName,
  chrome,
  handoff,
  events,
  latestTodo,
  onSession,
  dropRoot,
  filesOpen,
  onFilesOpenChange,
  scheduleOpen,
  onScheduleOpenChange,
  onPending,
  onScheduled,
}: ComposerProps) {
  const { host, token } = useShellData();
  const router = useRouter();
  const pointer = usePointerUI();
  const root = useRef<HTMLDivElement>(null);
  const tuneTrigger = useRef<HTMLButtonElement>(null);

  const { disabled, dormant } = composerAvailability(session, catalog);
  const structured = session !== null && fidelityFor(session.transport, catalog) === "structured";
  const attachmentsEnabled = session !== null && supportsAttachments(session.backend, catalog);
  const shells = session !== null && supportsShellCommands(session.transport, catalog);
  const composerField = useComposerField({
    sessionId,
    attachmentsEnabled,
    commands: structured,
    paths: !disabled,
    mentions: attachmentsEnabled,
    shells,
    controlCommands: chrome.controlCommands,
    draftName: chrome.draftName,
    handoff,
  });
  const { draft, setDraft, holdDraft, releaseDraft, field, attachments, completions, reportError, shell, shellCommand } = composerField;

  const openSession = useCallback((id: string) => router.push(`/session/${id}`), [router]);
  // For a control about to remove itself: its focus goes to the field. On touch
  // only a keyboard's focus moves, so a tap does not raise the on-screen one.
  const keepFocus = useCallback(() => {
    const control = document.activeElement;
    if (root.current?.contains(control) && (pointer || control?.matches(":focus-visible"))) field.current?.focus();
  }, [pointer, field]);
  // A new fork takes no message until its summary is made.
  const summarizing = useMemo(() => session !== null && isSummarizing(events, session.status), [events, session]);
  const { canSend, sending, stopping, failure, send, retry, dismiss, stop } = useComposerSend({
    host,
    token,
    sessionId,
    session,
    catalog,
    draft,
    shell,
    shellCommand,
    setDraft,
    holdDraft,
    releaseDraft,
    attachments,
    commandInvocation: completions.selectedCommandInvocation,
    controlCommands: chrome.controlCommands,
    resetCompletions: completions.reset,
    onPending,
    onOpenSession: openSession,
    onScheduled,
    held: summarizing,
  });

  const tuning = useComposerTuning({ host, token, session, catalog, onSession, onError: reportError });

  const todo = useMemo(() => currentTodoEvent(events, latestTodo), [events, latestTodo]);
  const tasks = useMemo(() => summarizeTodos(readTodoEntries(todo)), [todo]);
  const reportFailure = useFailureToast();
  const taskDock = useTaskDismissal({ host, token, sessionId, session, todo, onSession, onError: reportFailure });

  const focus = useSessionFocus({ host, token, sessionId, session, onSession });
  useComposerSizing(root, field, composerField.text, pointer);

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    // Safari delivers the Enter that confirms a composition after it ends, as 229.
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === "Tab" && event.shiftKey && tuning.cycleMode()) {
      event.preventDefault();
      return;
    }
    if (composerField.handleMenuKey(event) || composerField.handleShellKey(event)) return;
    if (!isModifiedEnterShortcut(event)) return;
    event.preventDefault();
    send("now");
  }

  // A command takes no files, completions or mentions, and is not scheduled.
  const actions: PlusAction[] = [
    ...(attachmentsEnabled
      ? [
          {
            id: "attach",
            label: "Attach files",
            icon: "paperclip" as const,
            disabled: disabled || shell,
            run: () => composerField.fileInput.current?.click(),
          },
          { id: "files", label: "Session files", icon: "files" as const, disabled: shell, run: () => onFilesOpenChange(true) },
        ]
      : []),
    ...(shells
      ? [{ id: "shell", label: "Run a command", icon: "terminal" as const, disabled: disabled || shell, run: composerField.enterShell }]
      : []),
    { id: "schedule", label: "Schedule message", icon: "clock", disabled: session === null || shell, run: () => onScheduleOpenChange(true) },
    ...(tasks && taskDock.dismissed ? [{ id: "tasks", label: "Show tasks", icon: "check" as const, run: taskDock.show }] : []),
    ...(structured
      ? [{ id: "command", label: "Insert command", icon: "slash" as const, disabled: disabled || shell, run: () => composerField.insert("/") }]
      : []),
    ...(attachmentsEnabled
      ? [{ id: "mention", label: "Insert mention", icon: "at" as const, disabled: disabled || shell, run: () => composerField.insert("@") }]
      : []),
  ];

  const tray = <ComposerTray key="tray" field={composerField} locked={sending} keepFocus={keepFocus} />;
  const input = (
    <ComposerInput
      key="input"
      field={composerField}
      placeholder={chrome.placeholder ?? `Reply to ${agentName}`}
      label="Reply"
      disabled={disabled}
      onKeyDown={onKeyDown}
    />
  );
  const plus = (
    <div key="plus" className={styles.plus}>
      <PlusMenu actions={actions} />
    </div>
  );
  const tune = (
    <div key="tune" className={styles.tune}>
      {session ? (
        <TuneControl
          tuning={tuning}
          triggerRef={tuneTrigger}
          agentName={agentName}
          disabled={disabled}
          focus={focus}
        />
      ) : null}
    </div>
  );
  const meta = (
    <div key="meta" className={styles.meta}>
      {focus.on ? (
        <FocusPill busy={focus.busy} onTurnOff={() => focus.set(false)} returnFocusRef={tuneTrigger} />
      ) : null}
      {tasks && !taskDock.dismissed ? <TasksControl tasks={tasks} onDismiss={taskDock.dismiss} /> : null}
      <UsageControl session={session} catalog={catalog} onSession={onSession} />
    </div>
  );
  const actionButtons = (
    <div key="actions" className={styles.actions}>
      {canInterrupt(session) ? (
        <StopButton
          stopping={stopping}
          onStop={() => {
            keepFocus();
            void stop();
          }}
        />
      ) : null}
      {shell ? (
        <SendButton
          run
          canSend={canSend}
          sending={sending}
          onSend={() => {
            keepFocus();
            send("now");
          }}
        />
      ) : (
        <SendControl canSend={canSend} sending={sending} dormant={dormant} onSend={send} keepFocus={keepFocus} />
      )}
    </div>
  );

  return (
    <div ref={root} className={styles.composer}>
      <ComposerMenus field={composerField} />
      {failure ? (
        <SendError
          failure={failure}
          onRetry={() => {
            keepFocus();
            retry();
          }}
          onOpenSession={openSession}
          onDismiss={() => {
            keepFocus();
            dismiss();
          }}
        />
      ) : null}
      <div className={styles.surface}>
        {pointer
          ? [tray, input, plus, tune, meta, actionButtons]
          : [tune, meta, <div key="break" className={styles.break} />, tray, plus, input, actionButtons]}
      </div>
      <span className={styles.announce} role="status" aria-live="polite">
        {tuning.announcement}
      </span>
      <ComposerDialogs
        field={composerField}
        session={session}
        disabled={disabled}
        exited={isExitedSession(session)}
        locked={sending}
        filesOpen={filesOpen}
        onFilesOpenChange={onFilesOpenChange}
        scheduleOpen={scheduleOpen}
        onScheduleOpenChange={onScheduleOpenChange}
        onScheduled={onScheduled}
        dropRoot={dropRoot}
      />
    </div>
  );
}
