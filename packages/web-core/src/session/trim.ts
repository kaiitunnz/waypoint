// Where a long transcript is cut, and what survives the cut.

import type { BackendCatalog } from "../backends";
import { itemIdForEvent, readToolName } from "../events";
import { isTodoListEvent } from "../todos";
import type { EventKind, EventRecord, EventsPage, PendingQuestionsSnapshot, SessionRecord } from "../types";
import { matchApprovals, pendingPlanApproval, pendingSessionApprovals } from "./approvals";
import { askCardState, indexAskQuestionEvidence } from "./askQuestion";
import { firstSequence, foldInto, minRawSequence } from "./transcript";
import { startsTurn, turnStartIndex } from "./turnBounds";

// The Settings choices for how many loaded events a transcript holds; "off" keeps them all.
export const TRIM_CHOICES = ["1000", "2000", "5000", "off"] as const;
type TrimChoice = (typeof TRIM_CHOICES)[number];
export const DEFAULT_TRIM_CHOICE: TrimChoice = "2000";
export const trimLimitFor = (choice: TrimChoice): number | null => (choice === "off" ? null : Number(choice));

// The server's `chat_page_messages` default, and the most raw events it puts on a page.
const PAGE_MESSAGES = 20;
const PAGE_EVENT_CAP = 2000;

const MESSAGE_KINDS: ReadonlySet<EventKind> = new Set(["user_input", "agent_output", "tool_call", "tool_result", "approval_request"]);

// What the server counts as one message: one reply, one call with its result, or one
// event of the other message kinds. Null for an event that is not a message.
function messageKey(event: EventRecord): string | null {
  if (!MESSAGE_KINDS.has(event.kind)) return null;
  const itemId = itemIdForEvent(event);
  if (itemId && event.kind === "agent_output") return `reply:${itemId}`;
  if (itemId && (event.kind === "tool_call" || event.kind === "tool_result")) return `call:${itemId}`;
  return `event:${event.sequence}`;
}

// As many messages as a fresh open shows: the page's own count where the server cut it at
// its message size, else at least that size's default.
export function messagesToKeep(page: EventsPage): number {
  const count = new Set(page.events.map(messageKey).filter((key) => key !== null)).size;
  return page.has_more && page.events.length < PAGE_EVENT_CAP ? count : Math.max(count, PAGE_MESSAGES);
}

// Where the server would start a page of the newest `count` messages: at the first of
// them, with the notes just ahead of it. 0 when there are no more than that.
function windowStart(events: readonly EventRecord[], count: number): number {
  const seen = new Set<string>();
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const key = messageKey(events[index]);
    if (key === null || seen.has(key)) continue;
    if (seen.size >= count) return index + 1;
    seen.add(key);
  }
  return 0;
}

interface Waiting {
  pendingQuestions: PendingQuestionsSnapshot | null;
  // With the catalog, says which approvals and plan the session screen offers a decision on.
  session: SessionRecord | null;
  catalog: BackendCatalog | undefined;
}

// The first event that has to stay: the latest turn's start, and anything waiting on the human.
function firstKept(events: EventRecord[], { pendingQuestions, session, catalog }: Waiting): number {
  const kept = [turnStartIndex(events, events.findLastIndex((event) => MESSAGE_KINDS.has(event.kind)))];
  const [approval] = pendingSessionApprovals(session, catalog, events);
  if (approval) kept.push(events.indexOf(approval));
  const evidence = indexAskQuestionEvidence(events);
  const question = events.findIndex(
    (event) => event.kind === "tool_call" && readToolName(event) === "AskUserQuestion" && askCardState(event, evidence, pendingQuestions).waiting,
  );
  if (question >= 0) kept.push(question);
  const plan = pendingPlanApproval(session, catalog, events);
  if (plan) kept.push(events.indexOf(plan.event));
  return Math.min(...kept);
}

// The last index at or before `wanted` where the events can be cut: no message, and no
// approval with its answer, lies across it, and every raw event ahead of it is older than
// every one after, so paging back from the first one kept returns exactly what was dropped.
// A todo card is exempt: every update of a list folds into its one card, which would hold
// the cut for as long as there are tasks (`passedTodoCards` carries what paging misses).
function cleanCut(events: readonly EventRecord[], wanted: number): number {
  const lastOfMessage = new Map<string, number>();
  const indexOf = new Map<EventRecord, number>();
  events.forEach((event, index) => {
    indexOf.set(event, index);
    const key = messageKey(event);
    if (key) lastOfMessage.set(key, index);
  });
  const answeredAt = new Map<number, number>();
  for (const { request, note } of matchApprovals(events).answered) answeredAt.set(indexOf.get(request)!, indexOf.get(note)!);
  // The lowest raw sequence from each index on.
  const oldestFrom = new Array<number>(events.length + 1).fill(Infinity);
  for (let index = events.length - 1; index >= 0; index -= 1) {
    oldestFrom[index] = Math.min(oldestFrom[index + 1], firstSequence(events[index]));
  }
  let cut = 0;
  // The furthest event tied to one already passed, and the newest raw sequence passed.
  let tied = -1;
  let newest = -Infinity;
  for (let index = 0; index <= wanted; index += 1) {
    if (tied < index && newest < oldestFrom[index]) cut = index;
    const event = events[index];
    const key = messageKey(event);
    tied = Math.max(tied, key ? lastOfMessage.get(key)! : index, answeredAt.get(index) ?? index);
    if (!isTodoListEvent(event)) newest = Math.max(newest, event.sequence);
  }
  return cut;
}

export interface TrimOptions extends Waiting {
  // The messages a fresh open shows.
  keptMessages: number;
  limit: number;
}

interface Trimmed {
  events: EventRecord[];
  dropped: EventRecord[];
  oldestSequence: number;
  // The kept events start where a turn does.
  headAtTurn: boolean;
}

// The events left after dropping the oldest, or null when none can go. The cut reaches
// back to the start of the turn it lands in, unless that would keep more than half the
// limit, so a trim leaves room before the next one.
export function trimTranscript(events: EventRecord[], options: TrimOptions): Trimmed | null {
  const windowAt = windowStart(events, options.keptMessages);
  if (windowAt === 0) return null;
  const kept = firstKept(events, options);
  // The turn the window lands in is its first message's: the notes ahead can end the turn before.
  const oldest = events.findIndex((event, index) => index >= windowAt && messageKey(event) !== null);
  const turn = turnStartIndex(events, Math.min(oldest, kept));
  const cut = cleanCut(events, events.length - turn <= options.limit / 2 ? turn : Math.min(windowAt, kept));
  if (cut <= 0) return null;
  const rest = events.slice(cut);
  return {
    events: rest,
    dropped: events.slice(0, cut),
    oldestSequence: minRawSequence(rest)!,
    headAtTurn: startsTurn(events, cut),
  };
}

const sameCard = (event: EventRecord, card: EventRecord): boolean =>
  event.kind === card.kind && itemIdForEvent(event) === itemIdForEvent(card);

// The todo cards to carry once a trim has moved the cursor to `oldestSequence`: paging back
// returns each without the updates it took from there on.
export function passedTodoCards(carried: readonly EventRecord[], dropped: readonly EventRecord[], oldestSequence: number): EventRecord[] {
  const passed = dropped.filter(
    (event) => isTodoListEvent(event) && itemIdForEvent(event) !== null && event.sequence >= oldestSequence,
  );
  return [...carried.filter((card) => !passed.some((event) => sameCard(event, card))), ...passed];
}

// Puts each carried card's state on the card paging brought back, and releases the cards
// that are loaded.
export function restoreTodoCards(events: EventRecord[], carried: EventRecord[]): { events: EventRecord[]; carried: EventRecord[] } {
  if (carried.length === 0) return { events, carried };
  const waiting = [...carried];
  const restored = events.map((event) => {
    const index = waiting.findIndex((card) => sameCard(event, card));
    if (index < 0) return event;
    const [card] = waiting.splice(index, 1);
    return card.sequence <= event.sequence ? event : foldInto(event, card);
  });
  return { events: restored, carried: waiting };
}
