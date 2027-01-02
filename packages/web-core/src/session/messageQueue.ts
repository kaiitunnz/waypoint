import { cronToLabel, isRecurring } from "../recurrence";
import type { HeldMessage, MessageSchedule, PeerSender } from "../types";
import { formatRelativeTime } from "../usage";
import { heldMessageOriginLabel, heldMessageText, holdReasonLabel, messageText } from "./heldMessages";
import { describeScheduledDelivery, pendingSchedulesSorted } from "./scheduledMessages";

// One queue for everything a session will receive later: messages it holds and
// messages scheduled for it.
export type QueueItem =
  | { kind: "held"; id: string; message: HeldMessage }
  | { kind: "scheduled"; id: string; schedule: MessageSchedule };

export type QueueAction = "release" | "sendNow" | "cancel";

// Held messages first, in the order they arrived, since they are waiting now;
// then pending schedules, soonest first.
export function buildMessageQueue(held: HeldMessage[], scheduled: MessageSchedule[]): QueueItem[] {
  return [
    ...held.map((message): QueueItem => ({ kind: "held", id: message.id, message })),
    ...pendingSchedulesSorted(scheduled).map((schedule): QueueItem => ({ kind: "scheduled", id: schedule.id, schedule })),
  ];
}

// The strip shows the latest held message, or the next scheduled one.
export function queueStripItem(queue: QueueItem[]): QueueItem | null {
  const held = queue.filter((item) => item.kind === "held");
  return held.at(-1) ?? queue[0] ?? null;
}

export function heldCount(queue: QueueItem[]): number {
  return queue.filter((item) => item.kind === "held").length;
}

export interface QueueItemView {
  origin: string;
  // Set on a message from a linked server, whose origin has an address behind it.
  sender: PeerSender | null;
  // A held message's age, or when a schedule delivers.
  when: string;
  // The repeat rule of a recurring schedule.
  cadence: string | null;
  // Why a held message has not gone out yet; a schedule's `when` says it.
  reason: string | null;
  // Only the human releases it.
  manual: boolean;
  text: string;
  // The text is a command, which is machine text.
  command: boolean;
  actions: QueueAction[];
}

export interface QueueViewOptions {
  focus: boolean;
}

export function sendNowOutcome(held: boolean): string {
  return held ? "Held: the session will send it when it can" : "Sent";
}

export function queueItemView(item: QueueItem, { focus }: QueueViewOptions): QueueItemView {
  if (item.kind === "held") {
    const { message } = item;
    const reason = holdReasonLabel(message, focus);
    return {
      origin: heldMessageOriginLabel(message),
      sender: message.peer_sender ?? null,
      when: formatRelativeTime(message.created_at),
      cadence: null,
      reason: reason.text,
      manual: reason.manual,
      text: heldMessageText(message),
      command: message.shell === true,
      actions: ["release", "cancel"],
    };
  }
  const { schedule } = item;
  return {
    origin: "Scheduled",
    sender: null,
    when: describeScheduledDelivery(schedule),
    cadence: isRecurring(schedule) ? cronToLabel(schedule.cron, schedule.timezone) : null,
    reason: null,
    manual: false,
    text: messageText(schedule.text, schedule.attachments?.length ?? 0),
    command: false,
    actions: ["sendNow", "cancel"],
  };
}
