import {
  isModelChangeEvent,
  isModelSwitchEvent,
  isPlanEvent,
  isTaskNotificationEvent,
  itemIdForEvent,
  planForEvent,
  readToolName,
} from "../events";
import { isTodoListEvent } from "../todos";
import type { EventRecord } from "../types";
import { stripAnsi } from "./terminalText";
import {
  bangCommand,
  isSentShell,
  isUserShellPair,
  shellNotes,
  shellSender,
  type ShellNote,
  type ShellSender,
  userShellCommand,
  USER_SHELL_TOOL,
} from "./userShell";

export interface ToolPair {
  call: EventRecord | null;
  result: EventRecord | null;
  // The latest task notification about the call.
  report?: EventRecord;
  itemId: string;
  ts: string;
  sequence: number;
}

// Identical notes folded into one: how many there were, and when the last came.
export interface Repeat {
  count: number;
  until: string;
}

// A command sent from Waypoint that the agent's stream has not shown: what the
// server noted of it, where it did.
export interface SentShell {
  note: ShellNote | null;
}

export type LeafItem =
  | { kind: "single"; event: EventRecord; repeat?: Repeat; shell?: SentShell }
  // `sentBy`: the session that sent the human's command this pair is.
  | { kind: "pair"; event: EventRecord; pair: ToolPair; sentBy?: ShellSender };

export type TranscriptItem =
  | LeafItem
  // `key`, set by `keepTurnKeys`, stands in for the one `itemKey` derives from the first item.
  | { kind: "tool_run"; items: LeafItem[]; key?: string }
  | { kind: "notification_run"; items: LeafItem[]; key?: string };

// The event that stands for a leaf item: a pair's call, else its result.
export function primaryEvent(item: LeafItem): EventRecord {
  return item.kind === "pair" ? (item.pair.call ?? item.pair.result ?? item.event) : item.event;
}

// A stable React key for an entry: it survives later events being appended and
// streamed deltas being merged in (an entry folded from deltas keeps its first id, not its
// sequence).
export function itemKey(item: TranscriptItem): string {
  switch (item.kind) {
    case "single":
      return item.event.id === undefined ? `seq-${item.event.sequence}` : `event-${item.event.id}`;
    case "pair":
      return `pair-${item.pair.itemId}`;
    default: {
      const first = item.items[0];
      return item.key ?? `${item.kind}-${first ? itemKey(first) : "empty"}`;
    }
  }
}

export function firstSequence(event: EventRecord): number {
  return event.first_sequence ?? event.sequence;
}

export function minRawSequence(events: EventRecord[]): number | null {
  let min: number | null = null;
  for (const event of events) {
    if (min === null || firstSequence(event) < min) {
      min = firstSequence(event);
    }
  }
  return min;
}

// The server stores a finished item's events as one, which holds all of them up to
// `whole_item_through`. It carries the last one's id and the first one's sequence.
function wholeItemThrough(event: EventRecord): number | null {
  const through = event.metadata?.whole_item_through;
  return typeof through === "number" ? through : null;
}

// A whole item as a client that merged it itself would hold it.
function asHeld(whole: EventRecord, through: number): EventRecord {
  return { ...whole, first_sequence: firstSequence(whole), sequence: through };
}

// The whole item's content under `held`'s id, which keys the transcript entry.
function takeWhole(held: EventRecord, whole: EventRecord, through: number): EventRecord {
  return {
    ...held,
    text: whole.text,
    metadata: { ...held.metadata, ...whole.metadata },
    ts: whole.ts,
    // `whole` may be an entry that has taken events since the item was merged.
    sequence: Math.max(through, whole.sequence),
    first_sequence: Math.min(firstSequence(held), firstSequence(whole)),
  };
}

export function foldOlderEvents(
  current: EventRecord[],
  older: EventRecord[],
): EventRecord[] {
  // `older` arrives ascending, each `sequence` before `current`'s; a whole item
  // among them may also hold what `current` does. Older events sharing an
  // item_id are replayed through mergeEvents into one accumulator per target,
  // which is then merged ahead of the matching current entry, so the result
  // equals a forward merge in true sequence order. Prepending text instead would
  // skip mergeEventText's per-kind rules, e.g. an accumulated tool_result delta
  // wins over a later snapshot.
  const seenIds = new Set<number>();
  const seenSequences = new Set<number>();
  for (const event of current) {
    if (typeof event.id === "number") seenIds.add(event.id);
    seenSequences.add(event.sequence);
  }
  const currentItemIndex = new Map<string, number>();
  for (let i = 0; i < current.length; i += 1) {
    const event = current[i];
    if (event.kind !== "agent_output" && event.kind !== "tool_result") continue;
    const itemId = itemIdForEvent(event);
    if (!itemId) continue;
    currentItemIndex.set(`${event.kind}:${itemId}`, i);
  }
  // For each target current index, the (single) accumulator EventRecord
  // built up from older events sharing that item_id, in sequence order.
  const accumulators = new Map<number, EventRecord>();
  // Older events that don't fold into anything currently visible.
  // Coalesced amongst themselves via mergeEvents — the forward pass is
  // correct here because they are sequence-ascending.
  let standalone: EventRecord[] = [];
  for (const event of older) {
    const through = wholeItemThrough(event);
    // A whole item may share its id or sequence with a loaded part of it.
    if (through === null) {
      if (typeof event.id === "number" && seenIds.has(event.id)) continue;
      if (seenSequences.has(event.sequence)) continue;
    }
    const itemId = itemIdForEvent(event);
    if ((event.kind === "agent_output" || event.kind === "tool_result") && itemId) {
      const targetIdx = currentItemIndex.get(`${event.kind}:${itemId}`);
      if (targetIdx !== undefined) {
        const existing = accumulators.get(targetIdx);
        if (existing === undefined) {
          accumulators.set(targetIdx, through === null ? event : asHeld(event, through));
        } else {
          // Replay mergeEvents on a one-element array to get the same
          // text/metadata combine the forward path would have produced.
          const merged = mergeEvents([existing], event);
          accumulators.set(targetIdx, merged[0]);
        }
        continue;
      }
    }
    standalone = mergeEvents(standalone, event);
  }
  let next = current;
  if (accumulators.size > 0) {
    next = current.map((event, index) => {
      const acc = accumulators.get(index);
      if (acc === undefined) return event;
      const held = wholeItemThrough(event);
      const olderThrough = wholeItemThrough(acc);
      // An entry that already holds the whole item may have taken events since.
      if (held !== null && olderThrough !== null && held >= olderThrough) {
        return { ...event, first_sequence: Math.min(firstSequence(acc), firstSequence(event)) };
      }
      // Accumulator first, current entry second: the order forward merging uses.
      const merged = mergeEvents([acc], event);
      return merged[0];
    });
  }
  return [...standalone, ...next];
}

export function mergeEvents(current: EventRecord[], incoming: EventRecord): EventRecord[] {
  const itemId = itemIdForEvent(incoming);
  const index =
    (incoming.kind === "agent_output" || incoming.kind === "tool_result") && itemId
      ? current.findIndex((event) => event.kind === incoming.kind && itemIdForEvent(event) === itemId)
      : -1;
  const through = wholeItemThrough(incoming);
  if (index !== -1) {
    const held = current[index];
    const heldThrough = wholeItemThrough(held);
    if (through !== null) {
      // The whole item replaces any part of it, unless what is held runs past it.
      if (held.sequence > through || (heldThrough !== null && heldThrough >= through)) return current;
      const next = current.slice();
      next[index] = takeWhole(held, incoming, through);
      return next;
    }
    // A late delivery of an event the whole item already holds.
    if (heldThrough !== null && incoming.sequence <= heldThrough) return current;
  }
  if (current.some((event) => event.id === incoming.id || event.sequence === incoming.sequence)) {
    return current;
  }
  if (index !== -1) {
    const next = current.slice();
    next[index] = foldInto(next[index], incoming);
    return next;
  }
  return [...current, through === null ? incoming : asHeld(incoming, through)];
}

// `existing` with a later update of the same item folded in.
export function foldInto(existing: EventRecord, incoming: EventRecord): EventRecord {
  return {
    ...existing,
    text: mergeEventText(existing, incoming),
    metadata: { ...existing.metadata, ...incoming.metadata },
    ts: incoming.ts,
    sequence: incoming.sequence,
    first_sequence: firstSequence(existing),
  };
}

function mergeEventText(existing: EventRecord, incoming: EventRecord): string {
  if (incoming.kind === "agent_output") {
    return `${existing.text}${incoming.text}`;
  }
  if (incoming.kind !== "tool_result") {
    return incoming.text;
  }
  if (isTodoListEvent(existing) || isTodoListEvent(incoming)) {
    return incoming.text || existing.text;
  }
  if (isToolResultDelta(incoming)) {
    return `${existing.text}${incoming.text}`;
  }
  if (isToolResultDelta(existing)) {
    return existing.text || incoming.text;
  }
  if (!existing.text) {
    return incoming.text;
  }
  if (!incoming.text || existing.text === incoming.text) {
    return existing.text;
  }
  const separator = existing.text.endsWith("\n") || incoming.text.startsWith("\n") ? "" : "\n";
  return `${existing.text}${separator}${incoming.text}`;
}

export function collapseSupersededPlanEvents(events: EventRecord[]): EventRecord[] {
  const latestPlanByItemId = new Map<string, EventRecord>();
  for (const event of events) {
    if (!isPlanEvent(event)) {
      continue;
    }
    const itemId = itemIdForEvent(event);
    if (itemId) {
      latestPlanByItemId.set(itemId, event);
    }
  }
  if (latestPlanByItemId.size === 0) {
    return events;
  }
  return events.filter((event) => {
    if (!isPlanEvent(event)) {
      return true;
    }
    const itemId = itemIdForEvent(event);
    return !itemId || latestPlanByItemId.get(itemId) === event;
  });
}

export function latestActionablePlanEvent(events: EventRecord[]): EventRecord | null {
  const decidedPlanIds = new Set<string>();
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index];
    const decisionPlanId = planDecisionItemId(event);
    if (decisionPlanId) {
      decidedPlanIds.add(decisionPlanId);
      continue;
    }
    const plan = planForEvent(event);
    if (!plan || event.kind === "approval_request") {
      continue;
    }
    return decidedPlanIds.has(plan.id) ? null : event;
  }
  return null;
}

function planDecisionItemId(event: EventRecord): string | null {
  const planItemId = event.metadata.plan_item_id;
  if (typeof planItemId !== "string" || !planItemId) {
    return null;
  }
  const decision = event.metadata.plan_decision;
  return typeof decision === "string" ? planItemId : null;
}

export function buildTranscriptItems(
  events: EventRecord[],
  notes: Map<number, ShellNote> = shellNotes(events),
): TranscriptItem[] {
  const result: LeafItem[] = [];
  const pairIndex = new Map<string, number>();
  for (const event of events) {
    if (event.kind !== "tool_call" && event.kind !== "tool_result") {
      result.push({ kind: "single", event });
      continue;
    }
    const itemId = itemIdForEvent(event);
    if (!itemId) {
      result.push({ kind: "single", event });
      continue;
    }
    const existingIdx = pairIndex.get(itemId);
    if (existingIdx === undefined) {
      const pair: ToolPair = {
        itemId,
        call: event.kind === "tool_call" ? event : null,
        result: event.kind === "tool_result" ? event : null,
        ts: event.ts,
        sequence: event.sequence,
      };
      pairIndex.set(itemId, result.length);
      result.push({ kind: "pair", event, pair });
      continue;
    }
    const item = result[existingIdx];
    if (item.kind !== "pair") {
      continue;
    }
    if (event.kind === "tool_call") {
      item.pair.call = event;
    } else {
      item.pair.result = item.pair.result
        ? mergeToolResultEvent(item.pair.result, event)
        : event;
    }
    item.pair.ts = event.ts;
    item.pair.sequence = Math.max(item.pair.sequence, event.sequence);
  }

  const items = foldShellMessages(result, notes);

  // "content"      → user messages, agent text, approvals, ask-questions:
  //                  always breaks (and terminates) the current tool run.
  // "tool"         → ordinary tool call/result pairs and singles, todos
  //                  included: join the run.
  // "notification" → task cards: consecutive ones batch into their own run.
  // "absorbed"     → system_note / status_update lifecycle noise: joins an
  //                  open tool run, whose collapsed run line holds it (a quiet
  //                  separator when expanded); otherwise ends the open run and
  //                  stands alone.
  function classifyItem(item: LeafItem): "content" | "tool" | "notification" | "absorbed" {
    if (item.kind === "pair") {
      const { call, result } = item.pair;
      const isSpecial = (e: EventRecord | null) =>
        e !== null && isStandaloneToolCard(readToolName(e));
      return isSpecial(call) || isSpecial(result) ? "content" : "tool";
    }
    const { event } = item;
    switch (event.kind) {
      case "user_input":
      case "agent_output":
      case "approval_request":
        return "content";
      case "tool_call":
      case "tool_result":
        return isStandaloneToolCard(readToolName(event)) ? "content" : "tool";
      default:
        if (isModelChangeEvent(event)) {
          // Switch divider stands alone; launch-time mismatch is absorbed.
          return isModelSwitchEvent(event) ? "content" : "absorbed";
        }
        if (isTaskNotificationEvent(event)) {
          // Consecutive task cards batch into their own run, so they neither
          // fold into an adjacent tool run nor stand alone one per card.
          return "notification";
        }
        return isPlanEvent(event) ? "content" : "absorbed";
    }
  }

  const grouped: TranscriptItem[] = [];
  // At most one run is open at a time: a tool item flushes an open notification
  // run and vice versa, so the accumulator carries its own kind.
  let run:
    | {
        kind: "tool" | "notification";
        items: LeafItem[];
      }
    | null = null;
  const flush = () => {
    if (!run) return;
    grouped.push({
      kind: run.kind === "tool" ? "tool_run" : "notification_run",
      items: run.items,
    });
    run = null;
  };

  for (const item of items) {
    const cls = classifyItem(item);
    if (cls === "tool" || cls === "notification") {
      if (run && run.kind !== cls) flush();
      if (!run) run = { kind: cls, items: [] };
      run.items.push(item);
    } else if (cls === "absorbed" && run?.kind === "tool") {
      run.items.push(item);
    } else {
      flush();
      grouped.push(item);
    }
  }
  flush();

  return grouped;
}

// A command the human sends from Waypoint is recorded as a `!command` message
// before the agent runs it, and a plain `!command` message may run as one on a
// Claude terminal. Each such message gives way to the first later call of its
// command that no earlier message claimed, a message sent from Waypoint before a
// plain one (a plain one may be only text for the model), so the command shows
// once, as that call's card. A message sent from Waypoint that is not claimed
// stands for its command, waiting for the agent.
function foldShellMessages(items: LeafItem[], notes: Map<number, ShellNote>): LeafItem[] {
  const unclaimed = new Map<string, { sent: number[]; plain: number[] }>();
  const claimed = new Set<number>();
  // The sender of the message each pair took over, by the pair's index.
  const senders = new Map<number, ShellSender>();
  items.forEach((item, index) => {
    if (item.kind === "single") {
      if (notes.has(item.event.sequence)) return;
      const command = bangCommand(item.event);
      if (command === null) return;
      let waiting = unclaimed.get(command);
      if (!waiting) {
        waiting = { sent: [], plain: [] };
        unclaimed.set(command, waiting);
      }
      (isSentShell(item.event) ? waiting.sent : waiting.plain).push(index);
    } else if (isUserShellPair(item.pair)) {
      const waiting = unclaimed.get(userShellCommand(item.pair));
      const earlier = waiting?.sent.shift() ?? waiting?.plain.shift();
      if (earlier !== undefined) {
        claimed.add(earlier);
        const message = items[earlier];
        const sender = message.kind === "single" ? shellSender(message.event) : null;
        if (sender) senders.set(index, sender);
      }
    }
  });
  const folded: LeafItem[] = [];
  items.forEach((item, index) => {
    if (claimed.has(index)) return;
    if (item.kind === "single" && isSentShell(item.event)) {
      folded.push({ ...item, shell: { note: notes.get(item.event.sequence) ?? null } });
      return;
    }
    const sentBy = senders.get(index);
    folded.push(item.kind === "pair" && sentBy ? { ...item, sentBy } : item);
  });
  return folded;
}

function mergeToolResultEvent(existing: EventRecord, incoming: EventRecord): EventRecord {
  return {
    ...existing,
    text: mergeEventText(existing, incoming),
    metadata: { ...existing.metadata, ...incoming.metadata },
    ts: incoming.ts,
    sequence: Math.max(existing.sequence, incoming.sequence),
  };
}

export function removeConfirmedOptimisticMessages<T extends { text: string }>(
  messages: T[],
  confirmedTexts: string[],
): T[] {
  const confirmedCounts = new Map<string, number>();
  for (const text of confirmedTexts) {
    confirmedCounts.set(text, (confirmedCounts.get(text) ?? 0) + 1);
  }
  if (confirmedCounts.size === 0) {
    return messages;
  }
  const next: T[] = [];
  for (const message of messages) {
    const count = confirmedCounts.get(message.text) ?? 0;
    if (count > 0) {
      confirmedCounts.set(message.text, count - 1);
      continue;
    }
    next.push(message);
  }
  return next;
}

export function isToolResultDelta(event: EventRecord): boolean {
  if (event.kind !== "tool_result") {
    return false;
  }
  const method = event.metadata?.method;
  return method === "item/commandExecution/outputDelta" || method === "item/fileChange/outputDelta";
}

// Tool calls that render as their own card instead of folding into a collapsed
// tool run.
export function isStandaloneToolCard(toolName: string | null): boolean {
  return toolName === "AskUserQuestion" || toolName === "SendUserFile" || toolName === USER_SHELL_TOOL;
}

export function sanitizeEvent(event: EventRecord): EventRecord {
  return {
    ...event,
    text: stripAnsi(event.text),
  };
}
