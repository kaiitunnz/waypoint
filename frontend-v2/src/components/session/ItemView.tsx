"use client";

import { attachmentSpecsFor } from "@waypoint/web-core/attachments";
import { parseTaskNotification, planTextForEvent } from "@waypoint/web-core/events";
import { parsePeerSender, peerMessageBody } from "@waypoint/web-core/links";
import { cardKindOf, pairCardKindOf } from "@waypoint/web-core/session/cardKind";
import { modelChangeText } from "@waypoint/web-core/session/cardText";
import { forkNoteKind, summaryKeepsMore } from "@waypoint/web-core/session/fork";
import { summarizeNotificationRun } from "@waypoint/web-core/session/taskNotificationView";
import {
  itemKey,
  primaryEvent,
  type LeafItem,
  type Repeat,
  type ToolPair,
  type TranscriptItem,
} from "@waypoint/web-core/session/transcript";
import { runCallsOf } from "@waypoint/web-core/session/turns";
import { type SentShell, sentShellView, type ShellSender, userShellView } from "@waypoint/web-core/session/userShell";
import type { EventRecord } from "@waypoint/web-core/types";

import { AnswerCard } from "./cards/AnswerCard";
import { AskCard } from "./cards/AskCard";
import { Bubble } from "./cards/Bubble";
import { ChangesNote } from "./cards/ChangesNote";
import { ForkNote } from "./cards/ForkNote";
import { ForkSummaryCard } from "./cards/ForkSummaryCard";
import { HeuristicCard } from "./cards/HeuristicCard";
import { PeerMark } from "./cards/PeerMark";
import { PlanCard } from "./cards/PlanCard";
import { Reasoning } from "./cards/Reasoning";
import { RunLine } from "./cards/RunLine";
import { ShellCard } from "./cards/ShellCard";
import { SentFiles } from "./cards/SentFiles";
import { SystemRule } from "./cards/SystemRule";
import { TaskNote } from "./cards/TaskNote";
import { RunNote } from "./cards/RunNote";
import { ToolRun } from "./cards/ToolRun";
import { useSessionContext } from "./SessionContext";

interface ItemViewProps {
  item: TranscriptItem;
  first: boolean;
  // This is the last run of a working session.
  live: boolean;
}

function NotificationRun({ items }: { items: LeafItem[] }) {
  const { full } = useSessionContext();
  const views = items.map((child) => parseTaskNotification(primaryEvent(child)));
  const cards = items.map((child, index) => {
    const event = primaryEvent(child);
    const view = views[index];
    return view ? <TaskNote key={itemKey(child)} view={view} event={event} /> : <RunNote key={itemKey(child)} child={child} />;
  });
  const kinds = views.flatMap((view) => (view ? [view.kind] : []));
  if (kinds.length < 2) return <>{cards}</>;
  const summary = summarizeNotificationRun(kinds);
  return (
    <RunLine phrase={summary.phrase} glyphs={summary.glyphs} defaultOpen={full}>
      {cards}
    </RunLine>
  );
}

function Single({
  event,
  first,
  repeat,
  shell,
}: {
  event: EventRecord;
  first: boolean;
  repeat?: Repeat;
  shell?: SentShell;
}) {
  const { full, structured, exited } = useSessionContext();
  if (!structured) return <HeuristicCard event={event} />;
  switch (cardKindOf(event)) {
    case "user_message": {
      const sender = parsePeerSender(event.metadata?.peer_sender);
      const text = sender && event.text ? peerMessageBody(event.text) : event.text;
      return (
        <>
          {sender ? <PeerMark sender={sender} /> : null}
          <Bubble tone="user" first={first} text={text} ts={event.ts} sequence={event.sequence} attachments={attachmentSpecsFor(event)} />
        </>
      );
    }
    case "ask_answer":
      return <AnswerCard event={event} first={first} />;
    case "user_shell":
      // The command as sent, until the agent's own record of it replaces it.
      return shell ? <ShellCard view={sentShellView(event, shell.note, !exited)} ts={event.ts} /> : null;
    case "agent_message":
      return <Bubble tone="agent" first={first} text={event.text} ts={event.ts} sequence={event.sequence} attachments={attachmentSpecsFor(event)} />;
    case "status":
      return <Bubble tone="agent" first={first} text={event.text} ts={event.ts} />;
    case "reasoning":
      return <Reasoning event={event} />;
    case "ask_question":
      return <AskCard event={event} />;
    case "send_file":
      return <SentFiles event={event} />;
    case "todo":
    case "tool":
      return <ToolRun items={[{ kind: "single", event }]} working={false} />;
    case "plan": {
      const plan = planTextForEvent(event);
      return plan ? <PlanCard plan={plan} ts={event.ts} /> : null;
    }
    case "model_switch":
      return <SystemRule glyph="⇄" text={modelChangeText(event)} ts={event.ts} />;
    case "task_notification": {
      const view = parseTaskNotification(event);
      return view ? <TaskNote view={view} event={event} /> : null;
    }
    case "diff_note":
      return <ChangesNote event={event} defaultOpen={full} />;
    case "rule": {
      const fork = forkNoteKind(event);
      if (fork === "summary") return <ForkSummaryCard text={event.text} keepsMore={summaryKeepsMore(event)} />;
      if (fork) return <ForkNote text={event.text} failed={fork === "failed"} />;
      return <SystemRule text={event.text} ts={event.ts} repeat={repeat} />;
    }
    case "heuristic":
      return <HeuristicCard event={event} />;
    case "none":
      return null;
  }
}

function UserShell({ pair, sentBy }: { pair: ToolPair; sentBy: ShellSender | null }) {
  const { exited } = useSessionContext();
  return <ShellCard view={userShellView(pair, !exited, sentBy)} ts={pair.call?.ts ?? pair.ts} />;
}

export function ItemView({ item, first, live }: ItemViewProps) {
  switch (item.kind) {
    case "tool_run":
      return <ToolRun items={item.items} working={live} />;
    case "notification_run":
      return <NotificationRun items={item.items} />;
    case "pair": {
      const calls = runCallsOf(item);
      if (calls.length > 0) return <ToolRun items={calls} working={live} />;
      const kind = pairCardKindOf(item.pair);
      if (kind === "send_file") return <SentFiles event={primaryEvent(item)} />;
      if (kind === "user_shell") return <UserShell pair={item.pair} sentBy={item.sentBy ?? null} />;
      return item.pair.call ? <AskCard event={item.pair.call} /> : null;
    }
    case "single":
      return <Single event={item.event} first={first} repeat={item.repeat} shell={item.shell} />;
  }
}
