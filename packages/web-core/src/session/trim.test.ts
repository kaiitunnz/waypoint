import { describe, expect, it } from "vitest";

import { ev, planMetadata } from "../test-helpers";
import type { EventKind, EventRecord, EventsPage, PendingQuestionsSnapshot } from "../types";
import { coalesce } from "./stream";
import { trimTranscript, windowMessages, type TrimOptions } from "./trim";
import { turnStart } from "./workingRow";

// A transcript written in order: each event takes the next sequence and a second.
function transcript() {
  const events: EventRecord[] = [];
  const add = (kind: EventKind, metadata: Record<string, unknown> = {}, text = "x", status = "running") => {
    const sequence = events.length + 1;
    events.push(ev(sequence, kind, text, { status, ...metadata }, { ts: new Date(Date.UTC(2026, 0, 1, 0, 0, sequence)).toISOString() }));
    return sequence;
  };
  const call = (id: string, tool = "Bash") => {
    add("tool_call", { item_id: id, tool_name: tool });
    add("tool_result", { item_id: id, tool_name: tool });
  };
  // A message, `calls` calls, a reply and the note that ends the turn: calls + 2 messages.
  const turn = (name: string, calls = 1, end = "idle") => {
    const start = add("user_input", {}, name);
    for (let index = 0; index < calls; index += 1) call(`${name}-${index}`);
    add("agent_output", { item_id: `${name}-reply` }, `${name} done`);
    add("system_note", {}, "turn over", end);
    return start;
  };
  return { events, add, call, turn };
}

const options = (extra: Partial<TrimOptions> = {}): TrimOptions => ({
  messages: 3,
  limit: 1000,
  pendingQuestions: null,
  planMode: false,
  ...extra,
});

const first = (events: EventRecord[], extra: Partial<TrimOptions> = {}) => trimTranscript(events, options(extra))?.events[0]?.sequence ?? null;

describe("windowMessages", () => {
  const page = (events: EventRecord[], has_more: boolean): EventsPage => ({ events, has_more, latest_todo: null, pending_questions: null });

  it("counts a full page's messages: a reply's deltas and a call with its result once each", () => {
    const { events, add, call } = transcript();
    add("user_input");
    add("agent_output", { item_id: "r" });
    add("agent_output", { item_id: "r" });
    call("a");
    add("system_note");
    for (let index = 0; index < 25; index += 1) call(`b${index}`);
    expect(windowMessages(page(events, true))).toBe(28);
  });

  it("takes at least the server's default where the page was not cut at its size", () => {
    const { events, turn } = transcript();
    turn("one");
    expect(windowMessages(page(events, false))).toBe(20);
    const capped = Array.from({ length: 2000 }, (_, index) => ev(index + 1, "agent_output", "d", { item_id: "r" }));
    expect(windowMessages(page(capped, true))).toBe(20);
  });
});

describe("trimTranscript", () => {
  it("keeps the window and reaches back to the start of the turn it lands in", () => {
    const { events, turn } = transcript();
    turn("one");
    turn("two");
    const three = turn("three");
    turn("four");
    // The three newest messages are in "four"; a window of four lands in "three".
    const cut = trimTranscript(events, options({ messages: 4 }))!;
    expect(cut.events[0].sequence).toBe(three);
    expect(cut.oldestSequence).toBe(three);
    expect(cut.headAtTurn).toBe(true);
    expect(cut.events).toEqual(events.slice(three - 1));
  });

  it("cuts at the message boundary where the whole turn would keep over half the size", () => {
    const { events, turn } = transcript();
    turn("long", 30);
    turn("last");
    const cut = trimTranscript(events, options({ messages: 6, limit: 40 }))!;
    // Six messages: "last" has three, and three more reach into "long".
    expect(cut.headAtTurn).toBe(false);
    const messages = new Set(cut.events.filter((event) => event.kind !== "system_note").map((event) => event.metadata.item_id ?? event.sequence));
    expect(messages.size).toBe(6);
    expect(cut.events.filter((event) => event.kind === "tool_call")).toHaveLength(cut.events.filter((event) => event.kind === "tool_result").length);
  });

  it("keeps the latest turn whole however long it is, running or ended", () => {
    for (const end of ["idle", "running"]) {
      const { events, add, turn } = transcript();
      turn("old");
      const long = turn("long", 40, end);
      // A note recorded after the turn does not make it any less the latest one.
      add("system_note", {}, "later", end);
      expect(first(events, { limit: 20 })).toBe(long);
    }
  });

  it("drops nothing when every loaded event is of the latest turn, or inside the window", () => {
    const { events, add, call } = transcript();
    add("user_input");
    for (let index = 0; index < 30; index += 1) call(`a${index}`);
    expect(trimTranscript(events, options())).toBeNull();
    const short = transcript();
    short.turn("one");
    short.turn("two");
    expect(trimTranscript(short.events, options({ messages: 20 }))).toBeNull();
  });

  it("keeps an approval waiting for its answer, and lets an answered one go", () => {
    const build = (answered: boolean) => {
      const { events, add, turn } = transcript();
      turn("one");
      const start = add("user_input");
      add("approval_request", { approval_id: "p1" });
      add("system_note", {}, "turn over", "idle");
      turn("three");
      turn("four");
      if (answered) add("system_note", { approval_id: "p1" }, "Approval response sent");
      return { events, start };
    };
    const waiting = build(false);
    expect(first(waiting.events)).toBe(waiting.start);
    // Its answer is at the end, so a cut between the two would leave the note answering another request.
    const resolved = build(true);
    expect(first(resolved.events)).toBeLessThanOrEqual(resolved.start + 1);
    const early = transcript();
    early.turn("one");
    early.add("approval_request", { approval_id: "p1" });
    early.add("system_note", { approval_id: "p1" }, "Approval response sent");
    early.turn("two");
    const kept = early.turn("three");
    expect(first(early.events)).toBe(kept);
  });

  it("keeps an open question's card, and lets an answered or closed one go", () => {
    const { events, add, turn } = transcript();
    turn("one");
    const start = add("user_input");
    add("tool_call", { item_id: "q", tool_name: "AskUserQuestion", tool_use_id: "q" }, "x", "waiting_input");
    add("system_note", { awaiting_answer: true }, "asked", "waiting_input");
    turn("three");
    turn("four");
    const open = { as_of_sequence: events.length, revision: 1, questions: [{ tool_use_id: "q", availability: "actionable" }] };
    expect(first(events, { pendingQuestions: open as unknown as PendingQuestionsSnapshot })).toBe(start);
    // No snapshot yet: it may be open.
    expect(first(events)).toBe(start);
    const closed = { as_of_sequence: events.length, revision: 2, questions: [] } as unknown as PendingQuestionsSnapshot;
    expect(first(events, { pendingQuestions: closed })).toBeGreaterThan(start);
  });

  it("keeps the plan waiting for approval while the session is in plan mode", () => {
    const { events, add, turn } = transcript();
    turn("one");
    const start = add("user_input");
    add("system_note", planMetadata("plan-1"), "plan", "idle");
    turn("three");
    turn("four");
    expect(first(events, { planMode: true })).toBeLessThanOrEqual(start + 1);
    expect(first(events)).toBeGreaterThan(start + 1);
  });

  it("never splits a call from its result, or a reply from its later deltas", () => {
    const { events, add, turn } = transcript();
    turn("one");
    add("user_input");
    const slow = add("tool_call", { item_id: "slow" });
    add("agent_output", { item_id: "r" }, "a");
    add("system_note", {}, "turn over", "idle");
    add("user_input");
    add("tool_result", { item_id: "slow" });
    add("agent_output", { item_id: "r" }, "b");
    add("system_note", {}, "turn over", "idle");
    const cut = trimTranscript(coalesce(events), options({ messages: 2 }))!;
    expect(cut.oldestSequence).toBeLessThanOrEqual(slow);
    expect(cut.events.map((event) => event.kind)).toContain("tool_call");
    expect(cut.events.find((event) => event.metadata.item_id === "r")?.text).toBe("ab");
  });

  it("pages back from the first raw event of a merged one", () => {
    const { events, add, turn } = transcript();
    turn("one");
    const early = add("agent_output", { item_id: "r" }, "a");
    add("agent_output", { item_id: "r" }, "b");
    add("system_note", {}, "turn over", "idle");
    const cut = trimTranscript(coalesce(events), options({ messages: 1 }))!;
    expect(cut.events[0].text).toBe("ab");
    expect(cut.oldestSequence).toBe(early);
  });

  it("is not held by a task card still taking updates", () => {
    const { events, add, turn } = transcript();
    const card = () => add("tool_result", { item_id: "card", item_type: "todo_list", tool_name: "TodoWrite" });
    turn("one");
    card();
    turn("two");
    const three = turn("three");
    card();
    expect(first(coalesce(events))).toBe(three);
  });

  it("leaves the latest turn's start where it was after a turn cut short", () => {
    const { events, add, turn } = transcript();
    turn("one", 1, "interrupted");
    // A late result of the interrupted turn, then the next message.
    add("tool_result", { item_id: "late" });
    add("user_input", {}, "two");
    for (let index = 0; index < 6; index += 1) add("tool_call", { item_id: `t${index}` });
    const cut = trimTranscript(events, options())!;
    expect(turnStart(cut.events).startedAt).toBe(turnStart(events).startedAt);
    expect(cut.headAtTurn).toBe(true);
  });
});
