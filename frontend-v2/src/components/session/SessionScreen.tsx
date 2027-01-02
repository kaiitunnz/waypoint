"use client";

import { useCallback, useDeferredValue, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { postAction } from "@waypoint/web-core/api";
import { assistantStrip, isAssistantAction, offersStarterPrompts } from "@waypoint/web-core/assistant";
import { useTerminalPane } from "@waypoint/web-core/hooks/useTerminalPane";
import {
  fidelityFor,
  hasTerminalPane,
  liveTerminal,
  supportsAttachments,
  useBackendCatalog,
} from "@waypoint/web-core/backends";
import { useAskQuestionState } from "@waypoint/web-core/hooks/useAskQuestionState";
import { useElementWidth } from "@waypoint/web-core/hooks/useElementWidth";
import { useOptimisticSends } from "@waypoint/web-core/hooks/useOptimisticSends";
import { useSessionScheduledMessages } from "@waypoint/web-core/hooks/useSessionScheduledMessages";
import { useSessionStream } from "@waypoint/web-core/hooks/useSessionStream";
import { useUnsentMessages } from "@waypoint/web-core/hooks/useUnsentMessages";
import { unsentStore } from "@waypoint/web-core/session/unsentStore";
import { useStableTurnKeys } from "@waypoint/web-core/hooks/useStableTurnKeys";
import { useTurnStart } from "@waypoint/web-core/hooks/useTurnStart";
import { COMPACT_HEADER_WIDTH, NAV_RAIL_WIDTH, railFolds } from "@waypoint/web-core/layoutRules";
import { renderedPaneWidth } from "@waypoint/web-core/paneResize";
import { pendingPlanApproval, pendingSessionApprovals } from "@waypoint/web-core/session/approvals";
import { isAgentBusy } from "@waypoint/web-core/session/connection";
import { draftStore } from "@waypoint/web-core/session/draftStore";
import { isSummarizing } from "@waypoint/web-core/session/fork";
import { canReconnect, inspectorActions, type InspectorActionId } from "@waypoint/web-core/session/inspectorActions";
import { assistantRedirect, screenChrome } from "@waypoint/web-core/session/screenChrome";
import { canFork, composerAvailability, isExitedSession } from "@waypoint/web-core/session/send";
import { deriveTranscript, TRANSCRIPT_DENSITIES, type TranscriptDensity } from "@waypoint/web-core/session/transcriptView";
import { workingStep } from "@waypoint/web-core/session/workingRow";
import { agentLabel, agentModelLabel, sessionStanding } from "@waypoint/web-core/sessionPresentation";
import type { SessionRecord } from "@waypoint/web-core/types";

import { useQuestionNotices } from "@/components/errors/useQuestionNotices";
import { Composer } from "@/components/composer/Composer";
import { FocusPill } from "@/components/composer/FocusPill";
import { TerminalCompose } from "@/components/composer/TerminalCompose";
import type { UnsentRunner } from "@/components/composer/useComposerSend";
import { useSessionFocus } from "@/components/composer/useSessionFocus";
import { ActionMenu, SessionMenu } from "@/components/sessions/SessionMenu";
import { useListDialogs } from "@/components/sessions/useListDialogs";
import { useSessionMenuActions } from "@/components/sessions/useSessionMenuActions";
import { useSwitcher } from "@/components/sessions/SwitcherProvider";
import { LoadFailed } from "@/components/ui/LoadFailed";
import { Icon } from "@/components/ui/Icon";
import { IconButton } from "@/components/ui/IconButton";
import { useToast } from "@/components/ui/Toast";
import { cx } from "@/lib/cx";
import { usePointerUI } from "@/lib/layout";
import { useLocalSetting } from "@/lib/local-setting";
import { useServerRouter } from "@/lib/server-router";
import { useAskingSessions } from "@/lib/server-connections";
import { useSessionsData, useShellData } from "@/lib/shell-data";
import { useTrimLimit } from "@/lib/transcript-trim";
import { useFailureToast } from "@/lib/useFailureToast";
import { PaneWidthProvider, WORKSPACE_PANE } from "@/components/workspace/PaneWidth";
import { useWorkspaceOpener } from "@/components/workspace/useWorkspaceOpener";
import { WorkspaceProvider, type WorkspaceBridge } from "@/components/workspace/WorkspaceProvider";
import { WorkspaceSheet } from "@/components/workspace/WorkspaceSheet";

import type { AssistantSide } from "./assistantSide";
import { AssistantStarters } from "./AssistantStarters";
import { AssistantStrip } from "./AssistantStrip";
import { AttentionStack } from "./attention/AttentionStack";
import { useSessionNotices } from "./attention/useSessionNotices";
import { DensityToggle } from "./DensityToggle";
import { useForkHandoff } from "./fork/forkHandoff";
import { MessageForkProvider } from "./fork/MessageFork";
import { useNewSession } from "./newSession/useNewSession";
import { panelToggle } from "./PanelButton";
import { screenMenus } from "./screenMenus";
import { AskControllerProvider, SessionContextProvider } from "./SessionContext";
import { SessionBar } from "./SessionBar";
import { SessionFooter } from "./SessionFooter";
import { SessionHeader } from "./SessionHeader";
import { SessionRail } from "./SessionRail";
import styles from "./SessionScreen.module.css";
import { SessionSheet } from "./inspector/SessionSheet";
import { SessionSettingsPane } from "./settings/SessionSettingsPane";
import { SideDrawer } from "./SideDrawer";
import { isWidePaneTab, SidePane, type PaneTab } from "./SidePane";
import { TerminalKeys } from "./terminal/TerminalKeys";
import { TerminalView } from "./terminal/TerminalView";
import { Transcript } from "./Transcript";
import type { TranscriptUnsent } from "./UnsentTurn";
import { useAssistantConfirm } from "./useAssistantConfirm";
import { useQuestionReveal } from "./useQuestionReveal";
import { useSessionPanels } from "./useSessionPanels";
import { useStarterSend } from "./useStarterSend";
import { ViewSwitch, type SessionView } from "./ViewSwitch";

const isNarrowHeader = (width: number) => width < COMPACT_HEADER_WIDTH;

// Where the focus returns when the new-session form closes and its button went with a drawer or the sheet: the
// rail's toggle on a pointer, the ⋯ button on touch.
const afterNewSession = () => panelToggle("rail") ?? document.querySelector<HTMLElement>("[data-session-details]");

interface SessionScreenProps {
  id: string;
  // The view asked for on arrival; a session without it shows its own.
  initialView: SessionView;
  // Told the chosen view, where the caller outlives the screen.
  onViewChange?: (view: SessionView) => void;
  assistant?: AssistantSide;
  // Beside a screen's fixed heading.
  headingExtra?: ReactNode;
}

export function SessionScreen({ id, initialView, onViewChange, assistant, headingExtra }: SessionScreenProps) {
  const chrome = screenChrome(assistant !== undefined);
  const pointer = usePointerUI();
  // What gives the message box the focus: the assistant's, or that of the fork this screen is new from.
  const forkHandoff = useForkHandoff(id);
  const handoff = assistant?.handoff ?? forkHandoff;
  // A wide pane folds the rail's column away; the fold is decided below, once the pane is known.
  const [railFolded, setRailFolded] = useState(false);
  const panels = useSessionPanels(railFolded, chrome.rail);
  const [measureConversation, narrowHeader] = useElementWidth(isNarrowHeader, false);
  const router = useServerRouter();
  const { host, token, serverRef, key: serverKey } = useShellData();
  const feed = useSessionsData();
  const switcher = useSwitcher();
  const { toast, dismiss } = useToast();
  const catalog = useBackendCatalog(host, token, null);
  const { limit: trimLimit } = useTrimLimit();
  const stream = useSessionStream(host, token, id, trimLimit, catalog);
  const { session, events, connection, pendingQuestions, hasOlder, loadingOlder, loadOlder, oldestSequence } = stream;
  const scheduled = useSessionScheduledMessages(host, token, id);
  const [filesOpen, setFilesOpen] = useState(false);
  const [scheduleOpen, setScheduleOpen] = useState(false);
  // The side pane's state is held here, so the pane drawn as a drawer comes back where it was left.
  const [paneTab, setPaneTab] = useState<PaneTab>("overview");
  // The settings form is mounted from the first visit to its tab until it is done or the pane
  // closes, so a draft survives a visit to another tab.
  const [settingsMounted, setSettingsMounted] = useState(false);
  const [settingsStaged, setSettingsStaged] = useState(false);
  // A change applied from the pane is going through: the pane and its tabs stay until it has been
  // seen to end, so a failure is always seen.
  const [settingsBusy, setSettingsBusy] = useState(false);
  const [sheetOpen, setSheetOpen] = useState(false);
  // The phone's explorer, a sheet; wider screens show it in the side pane.
  const [workspaceSheetOpen, setWorkspaceSheetOpen] = useState(false);
  // What the explorer provider fills, for the transcript's links to call once a surface is open.
  const workspaceBridge = useRef<WorkspaceBridge | null>(null);
  const [workspacePaneWidth, setWorkspacePaneWidth] = useState<number | undefined>(undefined);
  const reportFailure = useFailureToast();
  // The composer portals its drop overlay here.
  const [conversationNode, setConversationNode] = useState<HTMLElement | null>(null);

  const conversationRef = useCallback(
    (node: HTMLElement | null) => {
      setConversationNode(node);
      return measureConversation(node);
    },
    [measureConversation],
  );

  const [density, setDensity] = useLocalSetting<TranscriptDensity>("waypoint-session-density", TRANSCRIPT_DENSITIES, "summary");
  const [view, setViewState] = useState<SessionView>(initialView);
  const setView = useCallback(
    (next: SessionView) => {
      setViewState(next);
      onViewChange?.(next);
    },
    [onViewChange],
  );
  const switchView = (next: SessionView) => {
    if (next === view || settingsBusy) return;
    setView(next);
  };
  const goHome = useCallback(() => router.replace("/"), [router]);
  // The rail's menus act on any session; only a change to the open one affects this screen.
  const { setSession } = stream;
  const onRemoved = useCallback((removed: string) => (removed === id ? goHome() : undefined), [id, goHome]);
  const onUpdated = useCallback(
    (updated: SessionRecord) => {
      if (updated.id === id) setSession(updated);
    },
    [id, setSession],
  );
  const { onAction, rename, reattach, recordUpdate, dialogs } = useSessionMenuActions({ onRemoved, onUpdated, assistant: assistant?.settings });
  // The rail's rows may be other servers', where an id can be the same as this session's.
  const onRailRemoved = useCallback(
    (server: string, removed: string) => (server === serverKey ? onRemoved(removed) : undefined),
    [serverKey, onRemoved],
  );
  const onRailUpdated = useCallback(
    (server: string, updated: SessionRecord) => {
      if (server === serverKey) onUpdated(updated);
    },
    [serverKey, onUpdated],
  );
  const railDialogs = useListDialogs({ onRemoved: onRailRemoved, onUpdated: onRailUpdated });
  // A second reattach, from the menu or the question form, would restart the session the
  // first one restored; the ref stops a second tap before the next render.
  const [reconnecting, setReconnecting] = useState(false);
  const reconnectingRef = useRef(false);
  const assistantReattach = assistant?.reattach;
  const reconnect = useCallback(async () => {
    if (reconnectingRef.current) {
      // The assistant's store refuses a second call and says why; a session's second reattach is dropped.
      await assistantReattach?.();
      return;
    }
    reconnectingRef.current = true;
    setReconnecting(true);
    try {
      await (assistantReattach ? assistantReattach() : reattach(id));
    } finally {
      reconnectingRef.current = false;
      setReconnecting(false);
    }
  }, [assistantReattach, reattach, id]);
  const { ask, dialog: assistantDialog } = useAssistantConfirm(assistant, session, reconnect);
  // Reconnect by hand. A send or an answer revives the assistant without asking, as any session.
  const reconnectByHand = useCallback(() => {
    if (assistant) ask("reconnect");
    else void reconnect();
  }, [assistant, ask, reconnect]);

  // A failed first load fills the page; any later failure is a toast.
  const { error, errorCount } = stream;
  const loadFailed = !stream.loaded && error !== null;
  useEffect(() => {
    if (error && !loadFailed) toast({ message: error, tone: "error", key: "session-error" });
    // errorCount makes a repeated message a new event.
  }, [error, errorCount, loadFailed, toast]);
  useEffect(() => () => dismiss("session-error"), [dismiss]);

  useSessionNotices({ host, token, session, modelNotice: stream.modelNotice, clipboard: stream.clipboard });

  const redirect = assistant ? null : assistantRedirect(session ?? feed.sessions?.find((item) => item.id === id) ?? null, initialView, serverRef);
  useEffect(() => {
    if (redirect) router.replace(redirect);
  }, [redirect, router]);

  // A session the backend does not know keeps no unsent text.
  const notFound = stream.errorStatus === 404;
  useEffect(() => {
    if (!notFound) return;
    draftStore.forget(host, id);
    unsentStore.forget(host, id);
  }, [notFound, host, id]);

  const agent = session ? agentModelLabel(session, catalog) : "";
  const agentName = (session && agentLabel(session, catalog)) || "Agent";
  // The chip's state is deferred with the turns: the transcript keeps its place only across a
  // change of turns, so a chip leaving on its own would shift the view. A jump to the end
  // lands with the turns it came with.
  const { jumps } = stream;
  const live = useMemo(() => ({ events, hasOlder, loadingOlder, jumps }), [events, hasOlder, loadingOlder, jumps]);
  const shown = useDeferredValue(live);
  const rendered = shown.events;
  const optimistic = useOptimisticSends(rendered);
  const cwd = session?.cwd ?? "";

  const terminalOnly = session ? liveTerminal(session.transport, catalog) : false;
  const hasPane = session ? hasTerminalPane(session.transport, catalog) : false;
  const activeView: SessionView = terminalOnly ? "terminal" : hasPane ? view : "chat";
  const structured = session ? fidelityFor(session.transport, catalog) === "structured" : true;
  const full = density === "full";
  const terminal = useTerminalPane({
    host,
    token,
    sessionId: id,
    session,
    catalog,
    active: !loadFailed && !redirect && activeView === "terminal",
  });
  const terminalView = activeView === "terminal";
  const exited = isExitedSession(session);
  // A terminal-only transport takes its input in the pane, with a compose
  // drawer where the pane is interactive.
  const chatComposer = !loadFailed && !terminalOnly;
  const drawerComposer = !loadFailed && terminalOnly && terminal.interactive;
  const composing = chatComposer || drawerComposer;

  const approvals = useMemo(() => pendingSessionApprovals(session, catalog, events), [session, catalog, events]);
  const pendingPlan = useMemo(() => pendingPlanApproval(session, catalog, events), [session, catalog, events]);
  // The dock shows the plan only while no approval waits; until then it stays in the transcript.
  const dockedPlan = composing && approvals.length === 0 ? pendingPlan : null;
  const dockedPlanSequence = dockedPlan?.event.sequence ?? null;
  const transcript = useMemo(
    () => deriveTranscript(rendered, density, dockedPlanSequence),
    [rendered, density, dockedPlanSequence],
  );
  const turns = useStableTurnKeys(transcript.turns);
  // A turn runs by the same rule that offers Stop.
  const busy = session !== null && isAgentBusy(session, connection);
  // A new fork takes no message until its summary is made.
  const summarizing = useMemo(() => session !== null && isSummarizing(events, session.status), [events, session]);
  const turnStartedAt = useTurnStart({
    host,
    token,
    sessionId: id,
    events,
    oldestSequence,
    // A trim that cut at a turn's start leaves nothing older to search.
    hasOlder: hasOlder && !stream.headAtTurn,
    running: busy,
  });
  const step = useMemo(() => (busy ? workingStep(turns, rendered) : null), [busy, turns, rendered]);
  // The transcript's links call these; the screen shows the explorer where it has room for one.
  const showWorkspaceRef = useRef<(tab: "files" | "changes") => void>(() => undefined);
  const { openPath, openDiff } = useWorkspaceOpener({
    host,
    token,
    sessionId: id,
    bridgeRef: workspaceBridge,
    onShow: () => showWorkspaceRef.current("files"),
  });
  const canOpenFiles = composing && session !== null && supportsAttachments(session.backend, catalog);
  const openFiles = useMemo(() => (canOpenFiles ? () => setFilesOpen(true) : null), [canOpenFiles]);
  const openTerminal = useMemo(() => (hasPane ? () => setView("terminal") : null), [hasPane, setView]);
  const context = useMemo(
    () => ({ host, token, server: serverRef, sessionId: id, cwd, agentName, full, structured, exited, openFiles, openPath, openDiff, socketOpens: stream.socketOpens, noteSend: optimistic.noteSend, openTerminal }),
    [host, token, serverRef, id, cwd, agentName, full, structured, exited, openFiles, openPath, openDiff, stream.socketOpens, optimistic.noteSend, openTerminal],
  );

  const dormant = composerAvailability(session, catalog).dormant;
  const reconnectable = session !== null && canReconnect(session, dormant, assistant);
  const { onFailure: onReplyFailure, wrap: withReplyNotices } = useQuestionNotices({ sessionId: id, openTerminal });
  const questionController = useAskQuestionState({
    host,
    token,
    sessionId: id,
    snapshot: pendingQuestions,
    events,
    canReattach: reconnectable,
    reattach: reconnectByHand,
    onFailure: onReplyFailure,
  });
  const askController = useMemo(() => withReplyNotices(questionController), [withReplyNotices, questionController]);

  // Messages that did not go out. The composer sends them again; the transcript shows them.
  const unsentRunner = useRef<UnsentRunner>(null);
  const unsentMessages = useUnsentMessages({
    host,
    token,
    sessionId: id,
    events: rendered,
    loaded: stream.loaded,
    socketOpens: stream.socketOpens,
  });
  const unsent = useMemo<TranscriptUnsent>(
    () => ({
      messages: unsentMessages,
      retry: chatComposer ? (message) => unsentRunner.current?.retry(message) : undefined,
      edit: chatComposer ? (message) => unsentRunner.current?.edit(message) : undefined,
      canEdit: (message) => unsentRunner.current?.canEdit(message) ?? false,
      remove: (message) => unsentStore.drop(host, id, message.id),
    }),
    [unsentMessages, chatComposer, host, id],
  );

  const showChat = useCallback(() => setView("chat"), [setView]);
  const { reveal, onRevealed, revealQuestion } = useQuestionReveal({
    events,
    rendered,
    hasOlder,
    loadingOlder,
    loadOlder,
    density,
    setDensity,
    showChat,
  });

  const showDecision = useCallback(() => {
    // After the dialog has handed the focus back.
    window.setTimeout(() => conversationNode?.querySelector<HTMLElement>("[data-decision]")?.focus(), 0);
  }, [conversationNode]);
  const blockedWayOut = useCallback(() => {
    if (approvals.length > 0 || dockedPlan) return { label: "Show request", onSelect: showDecision };
    const question = pendingQuestions?.questions[0];
    if (question) return { label: "Show question", onSelect: () => revealQuestion(question.tool_use_id) };
    return openTerminal ? { label: "Open terminal", onSelect: openTerminal } : undefined;
  }, [approvals.length, dockedPlan, pendingQuestions, openTerminal, revealQuestion, showDecision]);

  const asking = feed.askSessionIds.has(id);
  const standing = session ? sessionStanding(session, asking || (pendingQuestions?.questions.length ?? 0) > 0, connection) : null;
  const askingSessions = useAskingSessions();
  const othersNeedYou = Math.max(0, askingSessions - (asking ? 1 : 0));

  const fullHeader = pointer && !narrowHeader;
  const viewSwitch = hasPane || terminalOnly ? <ViewSwitch value={activeView} onChange={switchView} variant={fullHeader ? "text" : "icon"} terminalOnly={terminalOnly} /> : null;
  const inlineDensity = fullHeader && activeView === "chat" ? <DensityToggle variant="inline" value={density} onChange={setDensity} /> : null;
  const menuDensity = pointer && narrowHeader && activeView === "chat" ? <DensityToggle variant="menu" value={density} onChange={setDensity} /> : null;
  const focus = useSessionFocus({ host, token, sessionId: id, session, onSession: stream.setSession });
  const reconnectAction = reconnectable ? { busy: reconnecting, run: reconnectByHand } : null;
  const sendStarter = useStarterSend({ host, token, sessionId: id, session, catalog, controlCommands: chrome.controlCommands, onPending: optimistic.add });
  const offerStarters =
    assistant !== undefined &&
    offersStarterPrompts(session, { loaded: stream.loaded, events: rendered, hasOlder: shown.hasOlder, pending: optimistic.pending.length });
  const stopped = assistant && session ? assistantStrip(session.status, assistant.supportsReattach) : null;
  const stoppedStrip = stopped ? <AssistantStrip strip={stopped} onAction={ask} /> : null;
  const resumeTerminal = async () => {
    try {
      await postAction(host, token, id, "resume");
    } catch (failure) {
      reportFailure(failure, "failed to resume the pane");
    }
  };
  const menus = screenMenus({
    reconnect: reconnectAction,
    terminal: terminalView
      ? {
          refresh: terminal.refresh,
          resume: !exited && session?.status !== "running" ? () => void resumeTerminal() : null,
          tools: chatComposer
            ? null
            : {
                focus: { on: focus.on, busy: focus.busy, toggle: () => void focus.set(!focus.on) },
                schedule: drawerComposer ? () => setScheduleOpen(true) : null,
                files: openFiles,
              },
        }
      : null,
  });
  const terminalMenu = <ActionMenu label="Terminal actions" title="Terminal" subtitle={agent} items={menus.terminal} />;
  const terminalViewRef = useRef<HTMLElement>(null);
  const columns = panels.mode === "columns";
  const railColumn = panels.rail.inColumn;
  const paneColumn = panels.pane.inColumn;
  const paneWide = isWidePaneTab(paneTab);
  const { railColumnOpen } = panels;
  // The rail folds by how much of the screen the open pane leaves the conversation, judged where the screen is measured.
  const railFoldsAt = useCallback(
    (screenWidth: number) =>
      railFolds({
        screenWidth,
        railOpen: railColumnOpen,
        paneOpen: paneColumn,
        paneWide,
        paneWidth: renderedPaneWidth(workspacePaneWidth, WORKSPACE_PANE, screenWidth + NAV_RAIL_WIDTH),
      }),
    [railColumnOpen, paneColumn, paneWide, workspacePaneWidth],
  );
  const [measureScreen, folds] = useElementWidth(railFoldsAt, railFoldsAt(typeof window === "undefined" ? 1200 : window.innerWidth - NAV_RAIL_WIDTH));
  if (railFolded !== folds) setRailFolded(folds);
  const closePaneDrawer = settingsBusy ? () => undefined : panels.closeDrawer;
  // Leaving the Settings tab keeps the form only while it holds a draft; a clean one reloads the
  // session's values on the next visit.
  const selectPaneTab = (tab: PaneTab) => {
    if (settingsBusy) return;
    if (paneTab === "settings" && tab !== "settings" && !settingsStaged) setSettingsMounted(false);
    setPaneTab(tab);
    if (tab === "settings") setSettingsMounted(true);
  };
  const finishPaneSettings = () => {
    setSettingsMounted(false);
    setPaneTab((tab) => (tab === "settings" ? "overview" : tab));
  };
  // Closing the pane any way (its toggle, the drawer's scrim) ends the settings draft.
  if (!paneColumn && panels.drawer !== "pane" && settingsMounted) {
    setSettingsMounted(false);
    if (paneTab === "settings") setPaneTab("overview");
  }
  const openPaneSettings = () => {
    selectPaneTab("settings");
    panels.pane.show();
  };
  // Brings the explorer up where this screen has room for it: the pane's tab, the pane as a drawer, or the phone's sheet.
  const showWorkspace = (tab: "files" | "changes") => {
    if (panels.mode === "none") {
      setWorkspaceSheetOpen(true);
      return;
    }
    selectPaneTab(tab);
    panels.pane.show();
  };
  // A changed file's diff: the Changes tab where the screen has a pane, the file view of the phone's sheet elsewhere.
  const openChange = (path: string) => {
    if (panels.mode === "none") {
      setWorkspaceSheetOpen(true);
      workspaceBridge.current?.open({ kind: "file", path, mode: "diff" });
      return;
    }
    showWorkspace("changes");
    workspaceBridge.current?.openChange(path);
  };
  // A fresh closure each render, so a request that resolves later opens what is current.
  useEffect(() => {
    showWorkspaceRef.current = showWorkspace;
  });

  const newSession = useNewSession(id, session, loadFailed ? (notFound ? "missing" : "failed") : null, afterNewSession, chrome.newSessionFromHere);
  const runAction = (surface: "pane" | "sheet") => (action: InspectorActionId) => {
    if (!session) return;
    // A dialog opens over the screen, not over the sheet it came from.
    if (surface === "sheet") setSheetOpen(false);
    if (assistant && isAssistantAction(action)) {
      ask(action);
      return;
    }
    switch (action) {
      case "switch":
        switcher.open();
        break;
      case "new":
        newSession.open();
        break;
      case "terminal":
        switchView("terminal");
        break;
      case "chat":
        switchView("chat");
        break;
      case "files":
        openFiles?.();
        break;
      case "workspace":
        showWorkspace("files");
        break;
      case "refresh":
        window.location.reload();
        break;
      case "reconnect":
        void reconnect();
        break;
      case "settings":
        // One editor and one draft: wherever a pane can open, Settings is its tab.
        if (panels.mode === "none") onAction(action, session);
        else openPaneSettings();
        break;
      case "rename":
      case "pin":
      case "unpin":
      case "fork":
      case "terminate":
      case "delete":
        onAction(action, session);
        break;
    }
  };
  const inspector =
    session === null
      ? null
      : {
          session,
          events,
          carriedBackground: stream.carriedBackground,
          latestTodo: stream.latestTodo,
          heldMessages: stream.heldMessages,
          scheduled,
          focus,
          onSession: stream.setSession,
          threadId: assistant?.threadId,
        };
  const actionsFor = (surface: "pane" | "sheet", target: SessionRecord) =>
    inspectorActions({ surface, session: target, hasPane, terminalOnly, view: activeView, dormant, hasFiles: openFiles !== null, canFork: chrome.forks && canFork(target, catalog), assistant });
  const paneInspector = inspector && {
    ...inspector,
    onOpenChange: openChange,
    actions: actionsFor("pane", inspector.session),
    onAction: runAction("pane"),
  };
  const paneSettingsView =
    settingsMounted && session ? (
      <SessionSettingsPane
        session={session}
        assistant={assistant?.settings}
        onApplied={recordUpdate}
        onDone={finishPaneSettings}
        onBusyChange={setSettingsBusy}
        onStagedChange={setSettingsStaged}
      />
    ) : null;
  const paneProps = {
    tab: paneTab,
    onTab: selectPaneTab,
    control: panels.pane,
    tabsLocked: settingsBusy,
    settings: paneSettingsView,
    settingsStaged,
    inspector: paneInspector,
  };
  const overflow = session ? (
    pointer ? (
      // The screen's own menu opens Settings in its pane; rows elsewhere open it over the screen.
      <SessionMenu
        session={session}
        subtitle={agent}
        header={menuDensity}
        onAction={(action, target) => (action === "settings" ? openPaneSettings() : onAction(action, target))}
        extra={menus.session}
        assistant={assistant && { supportsReattach: assistant.supportsReattach, ask: ask }}
        title={chrome.heading?.title}
      />
    ) : (
      <IconButton
        label="Session details"
        size="sm"
        aria-haspopup="dialog"
        aria-expanded={sheetOpen}
        data-session-details=""
        onClick={(event) => {
          // WebKit does not focus a clicked button, and the sheet's dialogs return the focus to what had it.
          event.currentTarget.focus({ preventScroll: true });
          setSheetOpen(true);
        }}
      >
        <Icon name="more" size={20} />
      </IconButton>
    )
  ) : null;

  const body = loadFailed ? (
    <div className={styles.failed}>
      {stream.errorStatus === 404 ? (
        <LoadFailed title="Session not found" actionLabel="All sessions" onRetry={() => router.push("/")} />
      ) : (
        <LoadFailed title="Couldn't load the session" error={stream.error} onRetry={stream.retry} />
      )}
    </div>
  ) : terminalView ? (
    <TerminalView
      ref={terminalViewRef}
      pane={terminal}
      exited={exited}
      reconnect={reconnectAction}
      lead={
        !chatComposer && focus.on ? (
          <FocusPill busy={focus.busy} onTurnOff={() => focus.set(false)} returnFocusRef={terminalViewRef} side="bottom" />
        ) : null
      }
      menu={terminalMenu}
    />
  ) : (
    <MessageForkProvider session={chrome.forks ? session : null} catalog={catalog} events={rendered}>
      <Transcript
        turns={turns}
        opening={offerStarters ? <AssistantStarters onSend={sendStarter} /> : undefined}
        status={session?.status ?? null}
        loading={stream.loading || rendered !== events}
        hasOlder={shown.hasOlder}
        loadingOlder={shown.loadingOlder}
        onLoadOlder={stream.loadOlder}
        hiddenCount={transcript.hiddenCount}
        onShowAll={() => setDensity("full")}
        jumps={shown.jumps}
        onFollow={stream.setFollowing}
        pending={optimistic.pending}
        unsent={unsent}
        sends={optimistic.sends}
        runningTurn={busy ? { ...(summarizing ? { word: "Summarizing", step: null } : { step }), startedAt: turnStartedAt } : null}
        reveal={reveal}
        onRevealed={onRevealed}
      />
    </MessageForkProvider>
  );

  // The explorer reads git and refreshes while something that shows it is on screen.
  const workspaceActive = paneColumn || panels.drawer === "pane" || sheetOpen || workspaceSheetOpen;
  // The phone's sheet gives way to the pane where the screen grows wide enough for one.
  if (workspaceSheetOpen && panels.mode !== "none") setWorkspaceSheetOpen(false);

  if (redirect) return null;

  return (
    <SessionContextProvider value={context}>
      <AskControllerProvider value={askController}>
        <WorkspaceProvider
          host={host}
          token={token}
          sessionId={id}
          active={workspaceActive}
          statusKey={session?.status ?? ""}
          bridgeRef={workspaceBridge}
        >
          <PaneWidthProvider wide={paneWide} onSettled={setWorkspacePaneWidth}>
            <div ref={measureScreen} className={cx(styles.screen, railColumn && styles.railOpen, paneColumn && styles.paneOpen)}>
              {railColumn ? (
                <SessionRail
                  currentId={id}
                  openDialog={railDialogs.openDialog}
                  onUpdated={onRailUpdated}
                  control={panels.rail}
                  onNewSession={newSession.open}
                />
              ) : null}
              <section ref={conversationRef} className={cx(styles.conv, terminalView && styles.terminal)} aria-label="Conversation">
                {pointer ? (
                  <SessionHeader
                    session={session}
                    agentName={agentName}
                    rename={rename}
                    standing={standing}
                    agent={agent}
                    onSwitch={switcher.open}
                    rail={chrome.rail ? panels.rail : undefined}
                    pane={panels.pane}
                    view={viewSwitch}
                    density={inlineDensity}
                    overflow={overflow}
                    heading={chrome.heading}
                    headingExtra={headingExtra}
                  />
                ) : (
                  <SessionBar
                    session={session}
                    agentName={agentName}
                    rename={rename}
                    standing={standing}
                    agent={agent}
                    othersNeedYou={othersNeedYou}
                    onSwitch={switcher.open}
                    rail={columns && chrome.rail ? panels.rail : undefined}
                    pane={columns ? panels.pane : undefined}
                    view={viewSwitch}
                    overflow={overflow}
                    heading={chrome.heading}
                    headingExtra={headingExtra}
                  />
                )}
                {body}
                <SessionFooter
                  dock={
                    session && (composing || stoppedStrip) ? (
                      <AttentionStack
                        session={session}
                        catalog={catalog}
                        approvals={approvals}
                        plan={dockedPlan?.plan ?? null}
                        pendingQuestions={pendingQuestions}
                        heldMessages={stream.heldMessages}
                        scheduled={scheduled}
                        sideQuestions={stream.sideQuestions}
                        sideQuestionArrivals={stream.sideQuestionArrivals}
                        onSession={stream.setSession}
                        onRevealQuestion={revealQuestion}
                        strip={stoppedStrip}
                      />
                    ) : null
                  }
                  keys={terminalView && terminal.keyInjection ? <TerminalKeys input={terminal.input} /> : null}
                  composer={
                    drawerComposer ? (
                      <TerminalCompose
                        sessionId={id}
                        session={session}
                        catalog={catalog}
                        chrome={chrome}
                        handoff={handoff}
                        connection={terminal.state}
                        submit={terminal.submit}
                        refocusPane={() => terminal.term.current?.focus()}
                        dropRoot={conversationNode}
                        filesOpen={filesOpen}
                        onFilesOpenChange={setFilesOpen}
                        scheduleOpen={scheduleOpen}
                        onScheduleOpenChange={setScheduleOpen}
                        onScheduled={scheduled.refresh}
                      />
                    ) : chatComposer ? (
                      <Composer
                        sessionId={id}
                        session={session}
                        catalog={catalog}
                        agentName={agentName}
                        chrome={chrome}
                        handoff={handoff}
                        summarizing={summarizing}
                        events={events}
                        latestTodo={stream.latestTodo}
                        onSession={stream.setSession}
                        dropRoot={conversationNode}
                        filesOpen={filesOpen}
                        onFilesOpenChange={setFilesOpen}
                        scheduleOpen={scheduleOpen}
                        onScheduleOpenChange={setScheduleOpen}
                        onPending={optimistic.add}
                        onScheduled={scheduled.refresh}
                        unsentRunner={unsentRunner}
                        blockedWayOut={blockedWayOut}
                      />
                    ) : null
                  }
                />
              </section>
              {paneColumn ? <SidePane {...paneProps} column /> : null}
              {panels.drawer === "rail" ? (
                <SideDrawer side="left" label="Sessions" onClose={panels.closeDrawer}>
                  <SessionRail
                    currentId={id}
                    openDialog={railDialogs.openDialog}
                    onUpdated={onRailUpdated}
                    control={panels.rail}
                    // The form opens over the screen, so the drawer gives way to it.
                    onNewSession={() => {
                      newSession.open();
                      panels.closeDrawer();
                    }}
                    onPick={panels.pickFromDrawer}
                  />
                </SideDrawer>
              ) : null}
              {panels.drawer === "pane" ? (
                <SideDrawer side="right" label="Session details" onClose={closePaneDrawer}>
                  <SidePane {...paneProps} />
                </SideDrawer>
              ) : null}
            </div>
            {!pointer && inspector && standing ? (
              <SessionSheet
                {...inspector}
                onOpenChange={(path) => {
                  setSheetOpen(false);
                  openChange(path);
                }}
                open={sheetOpen}
                onClose={() => setSheetOpen(false)}
                standing={standing}
                agent={agent}
                title={chrome.heading?.title}
                actions={actionsFor("sheet", inspector.session)}
                onAction={runAction("sheet")}
                density={activeView === "chat" ? <DensityToggle variant="inline" value={density} onChange={setDensity} /> : null}
              />
            ) : null}
            {panels.mode === "none" ? <WorkspaceSheet open={workspaceSheetOpen} onClose={() => setWorkspaceSheetOpen(false)} /> : null}
            {dialogs}
            {railDialogs.dialogs}
            {assistantDialog}
            {newSession.launcher}
          </PaneWidthProvider>
        </WorkspaceProvider>
      </AskControllerProvider>
    </SessionContextProvider>
  );
}
