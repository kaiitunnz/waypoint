"use client";

import { bodyBeyondFile, needsHref, titleAndPath } from "@waypoint/web-core/needsYou";
import { askBodyLine, askPreview, askTitle, decisionView, inlineCommand, planPreview } from "@waypoint/web-core/pendingAskActions";
import { revealRegionProps } from "@waypoint/web-core/revealField";
import type { PendingApprovalAsk, PendingPlanAsk } from "@waypoint/web-core/types";
import { splitPath } from "@waypoint/web-core/workspacePaths";

import { CommandText } from "@/components/session/cards/CommandText";
import { PathLabel } from "@/components/session/cards/PathLabel";
import { useStaleWord } from "@/components/shell/useStaleWord";
import { Button } from "@/components/ui/Button";
import { TextInput } from "@/components/ui/Field";
import { TitleText } from "@/components/ui/SummaryText";
import { cx } from "@/lib/cx";
import { useShellData } from "@/lib/shell-data";

import { DecisionButtons, useApprovalReply } from "./ApprovalReply";
import { AskCard } from "./AskCard";
import cardStyles from "./AskCard.module.css";
import { AskGone } from "./AskGone";
import { OpenHeadline, OpenLink } from "./AskOpen";
import { AskStatus } from "./AskStatus";
import styles from "./Ask.module.css";
import { useAskSessions } from "./useAskSessions";

interface DecisionAskProps {
  ask: PendingApprovalAsk | PendingPlanAsk;
  agent: string;
  now: number;
  openHref?: string;
}

// A tool approval or a plan approval.
export function DecisionAsk({ ask, agent, now, openHref }: DecisionAskProps) {
  const { serverRef } = useShellData();
  const { planBody } = decisionView(ask);
  const reply = useApprovalReply(ask);
  const stale = useStaleWord();
  const askSession = useAskSessions();
  const { cwd, fromScreen } = askSession(ask.session_id);
  const preview = askPreview(ask, cwd);
  // Only a command is decided here, and then the card shows it whole.
  const inline = inlineCommand(ask, fromScreen) !== null;
  const status = <AskStatus availability={ask.availability} phase={reply.phase} />;
  const file = preview?.kind === "path" ? preview.path : null;
  const { title: shownTitle, path: below } = titleAndPath(askTitle(ask, cwd), file, cwd);
  const title = <TitleText title={shownTitle} />;
  const headline = openHref ? <OpenHeadline href={openHref}>{title}</OpenHeadline> : <h3 className={styles.headline}>{title}</h3>;
  const command =
    preview?.kind === "command" ? (
      <div className={styles.command}>
        <CommandText text={preview.text} whole={inline} />
      </div>
    ) : null;
  const path =
    below !== null ? (
      <div className={styles.path}>
        <PathLabel {...splitPath(below)} full={below} />
      </div>
    ) : null;
  const body = bodyBeyondFile(askBodyLine(ask, cwd), ask.title, file, cwd);
  const gist =
    planBody !== null ? (
      <p className={styles.clamp}>{planPreview(planBody)}</p>
    ) : body && !command ? (
      <p className={styles.clamp}>{body}</p>
    ) : null;

  if (stale) {
    return (
      <AskCard ask={ask} agent={agent} now={now} linked={openHref === undefined}>
        <h3 className={cx(styles.headline, cardStyles.old)}>{title}</h3>
        <div className={cx(styles.review, path && !gist && styles.lone)}>
          <div className={cardStyles.old}>
            {command}
            {path}
            {gist}
          </div>
          <AskGone sessionId={ask.session_id} word={stale} />
        </div>
      </AskCard>
    );
  }

  if (!inline) {
    return (
      <AskCard ask={ask} agent={agent} now={now} linked={openHref === undefined}>
        {headline}
        <div className={cx(styles.review, path && !gist && styles.lone)}>
          <div>
            {command}
            {path}
            {gist}
          </div>
          <OpenLink href={openHref ?? needsHref(ask.id, serverRef)} label="Review" />
        </div>
        {status}
      </AskCard>
    );
  }

  return (
    <AskCard ask={ask} agent={agent} now={now} linked={openHref === undefined}>
      {headline}
      {command}
      <div {...revealRegionProps}>
        {reply.noteOpen ? (
          <div className={styles.note}>
            <TextInput autoFocus {...reply.noteProps} />
          </div>
        ) : null}
        <div className={styles.actions}>
          <DecisionButtons reply={reply} />
          {reply.offersNote ? (
            <Button variant="text" size="sm" className={styles.end} onClick={reply.openNote}>
              Add note
            </Button>
          ) : null}
        </div>
      </div>
      {status}
    </AskCard>
  );
}
