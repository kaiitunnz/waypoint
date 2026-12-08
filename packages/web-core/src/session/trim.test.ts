import { describe, expect, it } from "vitest";

import { ev, eventsPage, eventWriter, planMetadata, todoMetadata, turnEvents } from "../test-helpers";
import type { EventRecord, PendingQuestionsSnapshot, SessionRecord } from "../types";
import { mergeEvents } from "./transcript";
import { DEFAULT_TRIM_CHOICE, messagesToKeep, TRIM_CHOICES, trimLimitFor, trimTranscript, type TrimOptions } from "./trim";
import { turnStart } from "./workingRow";

// An `eventWriter` transcript that is built in place.
function transcript() {
  const events: EventRecord[] = [];
  const make = eventWriter();
  const add = (...args: Parameters<typeof make>) => {
    const event = make(...args);
    events.push(event);
    return event.sequence;
  };
  const call = (id: string) => {
    add("tool_call", { item_id: id, tool_name: "Bash" });
    add("tool_result", { item_id: id, tool_name: "Bash" });
  };
  const turn = (name: string, calls = 1, end = "idle") => {
    const written = turnEvents(make, name, calls, end);
    events.push(...written);
    return written[0].sequence;
  };
  return { events, add, call, turn };
}

const coalesced = (events: EventRecord[]) => events.reduce(mergeEvents, [] as EventRecord[]);

const sessionOf = (extra: Partial<SessionRecord> = {}) =>
  ({ id: "s1", backend: "codex", transport: "codex_app_server", permission_mode: "default", ...extra }) as SessionRecord;

const options = (extra: Partial<TrimOptions> = {}): TrimOptions => ({
  keptMessages: 3,
  limit: 1000,
  pendingQuestions: null,
  session: sessionOf(),
  catalog: undefined,
  ...extra,
});

const first = (events: EventRecord[], extra: Partial<TrimOptions> = {}) => trimTranscript(events, options(extra))?.events[0]?.sequence ?? null;

describe("trimLimitFor", () => {
  it("reads each Settings choice as a number of events, and off as no limit", () => {
    expect(TRIM_CHOICES.map(trimLimitFor)).toEqual([1000, 2000, 5000, null]);
    expect(trimLimitFor(DEFAULT_TRIM_CHOICE)).toBe(2000);
  });
});

describe("messagesToKeep", () => {
  it("counts a cut page's messages: a reply's deltas and a call with its result once each", () => {
    const { events, add, call } = transcript();
    add("user_input");
    add("agent_output", { item_id: "r" });
    add("agent_output", { item_id: "r" });
    call("a");
    add("system_note");
    for (let index = 0; index < 5; index += 1) call(`b${index}`);
    expect(messagesToKeep(eventsPage(events, true))).toBe(8);
  });

  it("takes at least the server's default where the page was not cut at its size", () => {
    const { events, turn } = transcript();
    turn("one");
    expect(messagesToKeep(eventsPage(events))).toBe(20);
    const capped = Array.from({ length: 2000 }, (_, index) => ev(index + 1, "agent_output", "d", { item_id: "r" }));
    expect(messagesToKeep(eventsPage(capped, true))).toBe(20);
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
    const cut = trimTranscript(events, options({ keptMessages: 4 }))!;
    expect(cut.events[0].sequence).toBe(three);
    expect(cut.oldestSequence).toBe(three);
    expect(cut.headAtTurn).toBe(true);
    expect(cut.events).toEqual(events.slice(three - 1));
  });

  it("cuts at the message boundary where the whole turn would keep over half the limit", () => {
    const { events, turn } = transcript();
    turn("long", 30);
    turn("last");
    const cut = trimTranscript(events, options({ keptMessages: 6, limit: 40 }))!;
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
    expect(trimTranscript(short.events, options({ keptMessages: 20 }))).toBeNull();
  });

  it("keeps an approval that is waiting or answered late, and lets one answered early go", () => {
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
    // Answered at the end: no cut falls between a request and its answer.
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

  it("lets an unanswered approval go where the screen offers no decision on it", () => {
    const { events, add, turn } = transcript();
    turn("one");
    add("approval_request");
    turn("two");
    const kept = turn("three");
    expect(first(events, { session: sessionOf({ backend: "claude_code", transport: "tmux" }) })).toBe(kept);
    expect(first(events)).toBeLessThan(kept);
  });

  it("keeps the plan waiting for approval only where the screen offers a decision on it", () => {
    const { events, add, turn } = transcript();
    turn("one");
    const start = add("user_input");
    add("system_note", planMetadata("plan-1"), "plan", "idle");
    turn("three");
    turn("four");
    const planning = sessionOf({ permission_mode: "plan" });
    expect(first(events, { session: planning })).toBeLessThanOrEqual(start + 1);
    expect(first(events)).toBeGreaterThan(start + 1);
    expect(first(events, { session: { ...planning, backend: "claude_code" } })).toBeGreaterThan(start + 1);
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
    const cut = trimTranscript(coalesced(events), options({ keptMessages: 2 }))!;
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
    const cut = trimTranscript(coalesced(events), options({ keptMessages: 1 }))!;
    expect(cut.events[0].text).toBe("ab");
    expect(cut.oldestSequence).toBe(early);
  });

  it("is not held by a todo card still taking updates", () => {
    const { events, add, turn } = transcript();
    const card = () => add("tool_result", todoMetadata("card"));
    turn("one");
    card();
    turn("two");
    const three = turn("three");
    card();
    expect(first(coalesced(events))).toBe(three);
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

  it("does not call a late result of a turn cut short the start of a turn", () => {
    const { events, add, turn } = transcript();
    turn("one", 1, "interrupted");
    const late = add("tool_result", { item_id: "late" });
    add("user_input", {}, "two");
    for (let index = 0; index < 6; index += 1) add("tool_call", { item_id: `t${index}` });
    const cut = trimTranscript(events, options({ keptMessages: 8 }))!;
    expect(cut.events[0].sequence).toBe(late);
    // The latest turn's start is found only by searching what is older.
    expect(cut.headAtTurn).toBe(false);
  });
});
