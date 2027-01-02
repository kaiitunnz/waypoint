"use client";

import { useCallback, useMemo, type ReactNode } from "react";

import { humaniseBackend } from "@waypoint/web-core/backends";
import { useApprovalRequest } from "@waypoint/web-core/hooks/useApprovalRequest";
import { useAskQuestionState } from "@waypoint/web-core/hooks/useAskQuestionState";
import { useServerNow } from "@waypoint/web-core/hooks/useServerNow";
import { rowKey } from "@waypoint/web-core/merged";
import { askUserQuestions, titleAndPath } from "@waypoint/web-core/needsYou";
import { askPreview, askTitle, decideAsk, decisionView, needsTerminal } from "@waypoint/web-core/pendingAskActions";
import { approvalCopyText } from "@waypoint/web-core/session/approvals";
import { askFormView } from "@waypoint/web-core/session/askQuestion";
import { formatSessionTime } from "@waypoint/web-core/sessionPresentation";
import { requestText, type AskSession } from "@waypoint/web-core/session/wholeRequest";
import { sessionHref, sessionTerminalHref } from "@waypoint/web-core/shellNav";
import type { PendingApprovalAsk, PendingAsk, PendingPlanAsk, PendingQuestionAsk } from "@waypoint/web-core/types";

import { useQuestionNotices } from "@/components/errors/useQuestionNotices";
import { AtServer } from "@/components/shell/AtServer";
import { useStaleWord } from "@/components/shell/useStaleWord";
import { ApprovalBody } from "@/components/session/attention/ApprovalBody";
import { AskFormView } from "@/components/session/attention/AskForm";
import { DecisionCard } from "@/components/session/attention/DecisionCard";
import { RequestWarnings } from "@/components/session/attention/RequestWarnings";
import { AskControllerProvider, SessionContextProvider } from "@/components/session/SessionContext";
import askStyles from "@/components/sessions/Ask.module.css";
import { AskGone } from "@/components/sessions/AskGone";
import { useAskLocks } from "@/components/sessions/AskLocks";
import { SourceLine } from "@/components/sessions/SourceLine";
import { useAskResponder } from "@/components/sessions/useAskResponder";
import { useAskSessions } from "@/components/sessions/useAskSessions";
import { LoadFailed } from "@/components/ui/LoadFailed";
import { StatusLamp } from "@/components/ui/StatusLamp";
import { TitleText } from "@/components/ui/SummaryText";
import { usePointerUI } from "@/lib/layout";
import { useSessionsData, useShellData } from "@/lib/shell-data";

import { DetailFrame, DetailState } from "./DetailFrame";
import { RequestFields } from "./RequestFields";
import { useDetailContext } from "./useDetailContext";
import styles from "./AskDetail.module.css";

const NO_EVENTS: never[] = [];
const noop = () => {};

// What stands in place of the answers where the server in scope is not heard from.
function useGone(sessionId: string): ReactNode {
  const stale = useStaleWord();
  if (!stale) return undefined;
  return (
    <div className={askStyles.goneRow}>
      <AskGone sessionId={sessionId} word={stale} />
    </div>
  );
}

function QuestionDetail({ ask }: { ask: PendingQuestionAsk }) {
  const { host, token, key } = useShellData();
  const locks = useAskLocks();
  const lockId = rowKey(key, ask.id);
  // The phase of a reply the row sent: the form has a reply of its own.
  const { phase: held } = useAskResponder(ask.id, ask.session_id);
  // Reports the form's reply to AskLocks, so the ask's row waits while the form sends.
  const track = useCallback(
    async (request: Promise<boolean>) => {
      locks?.setPhase(lockId, { state: "sending", retrying: false });
      const sent = await request;
      locks?.setPhase(lockId, sent ? { state: "sent" } : { state: "idle" });
    },
    [locks, lockId],
  );
  const { onFailure, wrap } = useQuestionNotices({ sessionId: ask.session_id, noticeKey: ask.id, track });
  const controller = useAskQuestionState({
    host,
    token,
    sessionId: ask.session_id,
    snapshot: null,
    events: NO_EVENTS,
    canReattach: false,
    reattach: noop,
    onFailure,
  });
  // The row's notice shares the form's key, so a changed answer drops that too.
  const shared = useMemo(() => wrap(controller), [controller, wrap]);
  const questions = useMemo(() => askUserQuestions(ask), [ask]);
  const toolUseId = ask.question.tool_use_id;
  const { entry } = askFormView(questions, controller.draft(toolUseId));
  const gone = useGone(ask.session_id);

  return (
    <section className={styles.card} aria-label={ask.title}>
      <h1 className={styles.headline}>{entry?.question ?? ask.title}</h1>
      <AskControllerProvider value={shared}>
        <AskFormView
          toolUseId={toolUseId}
          questions={questions}
          headed
          formState={ask.availability}
          held={held}
          submitKey
          gone={gone}
        />
      </AskControllerProvider>
    </section>
  );
}

interface RequestDetailProps {
  ask: PendingApprovalAsk | PendingPlanAsk;
  session: AskSession;
  agent: string;
}

function RequestDetail({ ask, session, agent }: RequestDetailProps) {
  const { host, token } = useShellData();
  const { request, retry } = useApprovalRequest(host, token, ask, session);
  const shown = request.status === "ready" ? request : null;
  // A tool without a view of its own is shown by its fields, and so is what was only
  // read off the screen.
  const view =
    shown && !shown.unverified && !(shown.body.kind === "raw" && shown.fields.tool_input) ? shown.body : null;
  const { actions, supportsNote } = decisionView(ask);
  const context = useDetailContext(ask.session_id, session.cwd, agent);
  const text = ask.body ?? ask.title;
  const preview = askPreview(ask, session.cwd);
  // The typed view names an edit's file, so the title need not.
  const { title: heading } = titleAndPath(askTitle(ask, session.cwd, request), view && preview?.kind === "path" ? preview.path : null, session.cwd);
  const copyText = view ? approvalCopyText(view, text) : shown ? requestText(shown.fields) : text;
  const gone = useGone(ask.session_id);

  return (
    <SessionContextProvider value={context}>
      <DecisionCard
        roomy
        title={<TitleText title={heading} aside={heading.agentType} />}
        copyText={copyText}
        copyLabel={ask.kind === "plan_approval" && !shown?.unverified ? "Copy plan" : "Copy request"}
        // Nothing is decided on part of a request.
        locked={!shown?.whole}
        actions={actions.map((action) => ({
          id: action.decision,
          label: action.label,
          primary: action.decision === "accept",
        }))}
        supportsNote={supportsNote}
        availability={ask.availability}
        gone={gone}
        lockId={ask.id}
        // The card retries a not-ready agent itself.
        decide={(decision, note) => decideAsk(host, token, ask, decision, note, { attempts: 1 })}
      >
        {shown ? (
          <>
            <RequestWarnings warnings={shown.warnings} />
            {view ? <ApprovalBody body={view} whole /> : null}
            <RequestFields fields={shown.fields} />
            {shown.lockNote ? <p className={styles.note}>{shown.lockNote}</p> : null}
          </>
        ) : request.status === "loading" ? (
          <p className={styles.note}>Loading…</p>
        ) : (
          <LoadFailed line title="Couldn't load the request" onRetry={retry} />
        )}
      </DecisionCard>
    </SessionContextProvider>
  );
}

function AskView({ ask }: { ask: PendingAsk }) {
  const { catalog, serverRef } = useShellData();
  const now = useServerNow(30_000);
  const pointer = usePointerUI();
  const agent = humaniseBackend(ask.session_backend, catalog);
  const askSession = useAskSessions();
  const session = askSession(ask.session_id);
  const stale = useStaleWord();
  const terminal = ask.kind !== "question" && needsTerminal(ask, session.fromScreen);
  const href = terminal ? sessionTerminalHref(ask.session_id, serverRef) : sessionHref(ask.session_id, serverRef);
  // A stale ask has no lamp. In the header the line keeps the room, and above the card it starts
  // where the card's title does.
  const slot = pointer ? <StatusLamp state="exited" size="sm" flat /> : undefined;
  const source = (
    <SourceLine
      lead={stale ? slot : <StatusLamp state="needs" size="sm" flat />}
      name={ask.session_title}
      href={pointer ? href : undefined}
      kind={<AtServer text={agent} />}
      time={<time dateTime={ask.created_at}>{formatSessionTime(ask.created_at, now)}</time>}
    />
  );
  return (
    <DetailFrame source={source} sessionId={ask.session_id} terminal={terminal}>
      {ask.kind === "question" ? (
        <QuestionDetail ask={ask} />
      ) : (
        <RequestDetail ask={ask} session={session} agent={agent} />
      )}
    </DetailFrame>
  );
}

export function AskDetail({ id, sessionId }: { id: string; sessionId: string }) {
  const { pendingAsks } = useSessionsData();
  if (!pendingAsks) return <DetailState title="Loading…" />;
  const ask = pendingAsks.items.find((item) => item.id === id);
  if (!ask) return <DetailState title="No longer waiting" sessionId={sessionId} />;
  return <AskView ask={ask} />;
}
