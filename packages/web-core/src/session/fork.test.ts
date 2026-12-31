import { describe, expect, it } from "vitest";

import type { EventKind, EventRecord, ForkEnd, ForkOptions } from "../types";
import {
  defaultForkStart,
  forkEndRows,
  forkMessages,
  forkNoteKind,
  forkOriginLines,
  forkPoints,
  forkPointsAt,
  forkStartChoices,
  forkStartMessages,
  forkableMessages,
  isSummarizing,
  keptForkStart,
  olderForkMessages,
  olderForkStarts,
  oneLine,
  sameEnd,
} from "./fork";
import { buildTranscriptItems } from "./transcript";

let sequence = 0;
const event = (kind: EventKind, text = "", metadata: Record<string, unknown> = {}): EventRecord => ({
  session_id: "s",
  ts: "2026-01-01T00:00:00Z",
  kind,
  text,
  metadata,
  sequence: (sequence += 1),
});
const said = (text: string, metadata?: Record<string, unknown>) => event("user_input", text, metadata);
const reply = (text: string) => event("agent_output", text);
const origin = (coming = false) => event("system_note", "Forked from “A”", { method: "waypoint.fork_origin", ...(coming && { summary_coming: true }) });

const all: ForkOptions = { messages: { from_sequence: 1 }, compaction: { at: "2026-01-01T00:00:10Z", ends: true }, summary: { focus: true } };
const none: ForkOptions = { messages: null, compaction: null, summary: null };
const at = (seconds: number, record: EventRecord): EventRecord => ({ ...record, ts: `2026-01-01T00:00:${String(seconds).padStart(2, "0")}Z` });

describe("where a fork can start", () => {
  const before = at(5, said("before the compaction"));
  const after = at(15, said("after it"));
  const events = [before, after];

  it("offers the last compaction for an end after it, and selects it there", () => {
    expect(forkStartChoices(all, null, events)).toEqual(["beginning", "compaction", "summary", "nothing"]);
    expect(defaultForkStart(all, { kind: "through", sequence: after.sequence }, events)).toBe("compaction");
    expect(defaultForkStart(all, { kind: "compaction" }, events)).toBe("compaction");
    expect(forkStartChoices(all, { kind: "through", sequence: before.sequence }, events)).toEqual(["beginning", "summary", "nothing"]);
    expect(defaultForkStart(all, { kind: "before", sequence: before.sequence }, events)).toBe("beginning");
  });

  it("is the beginning or nothing where the session offers no other", () => {
    expect(forkStartChoices(none, null, events)).toEqual(["beginning", "nothing"]);
    expect(forkStartChoices(null, null, events)).toEqual(["beginning", "nothing"]);
    // An older server forks everything whatever it is asked for.
    expect(forkStartChoices({ ...none, whole_only: true }, null, events)).toEqual(["beginning"]);
  });
});

describe("the messages a fork can start at", () => {
  const events = [at(2, said("one")), at(5, said("two")), at(15, said("three")), reply("ok"), at(20, said("four"))];
  const [one, two, three, , four] = events;
  const listed = (options: ForkOptions, end: ForkEnd | null) => forkStartMessages(options, end, events).map((point) => point.text);

  it("come after the last compaction, for an end after it", () => {
    expect(listed(all, null)).toEqual(["four", "three"]);
    expect(listed(all, { kind: "through", sequence: four.sequence })).toEqual(["four", "three"]);
    expect(listed(all, { kind: "before", sequence: four.sequence })).toEqual(["three"]);
    expect(listed(all, { kind: "before", sequence: three.sequence })).toEqual([]);
    expect(listed(all, { kind: "compaction" })).toEqual([]);
  });

  it("stand before an earlier end", () => {
    expect(listed(all, { kind: "through", sequence: two.sequence })).toEqual(["two", "one"]);
    expect(listed(all, { kind: "before", sequence: two.sequence })).toEqual(["one"]);
  });

  it("are all of them without a compaction, or with one of unknown time", () => {
    expect(listed({ ...all, compaction: null }, null)).toEqual(["four", "three", "two", "one"]);
    expect(listed({ ...all, compaction: { at: null, ends: false } }, null)).toEqual(["four", "three", "two", "one"]);
  });

  it("are none where the session cuts no fork at a message", () => {
    expect(listed(none, null)).toEqual([]);
  });

  it("may go further back until one from before the compaction is held", () => {
    expect(olderForkStarts(all, null, events)).toBe(false);
    expect(olderForkStarts(all, null, events.slice(2))).toBe(true);
    expect(olderForkStarts(all, { kind: "through", sequence: two.sequence }, events)).toBe(true);
    expect(olderForkStarts(all, { kind: "compaction" }, events)).toBe(false);
    expect(olderForkStarts(none, null, events)).toBe(false);
  });

  it("stay chosen while the end takes them", () => {
    expect(keptForkStart(three.sequence, all, null, events)).toBe(three.sequence);
    expect(keptForkStart(three.sequence, all, { kind: "through", sequence: one.sequence }, events)).toBe("beginning");
    expect(keptForkStart("nothing", all, { kind: "through", sequence: one.sequence }, events)).toBe("nothing");
    expect(keptForkStart("compaction", all, { kind: "through", sequence: one.sequence }, events)).toBe("beginning");
  });
});

describe("what a fork asks for", () => {
  it("sends nothing for everything, else its start and end", () => {
    expect(forkPoints("beginning", null, all)).toBeUndefined();
    // "Nothing" takes no end, whatever the dialog still holds.
    expect(forkPoints("nothing", { kind: "through", sequence: 9 }, all)).toEqual({ start: { kind: "nothing" } });
    expect(forkPoints("compaction", { kind: "compaction" }, all)).toEqual({ start: { kind: "compaction" }, end: { kind: "compaction" } });
    expect(forkPoints("summary", null, all, " the tests ")).toEqual({ start: { kind: "summary", focus: "the tests" } });
    expect(forkPoints("summary", null, { ...all, summary: { focus: false } }, "x")).toEqual({ start: { kind: "summary", focus: "" } });
    expect(forkPoints(7, { kind: "through", sequence: 9 }, all)).toEqual({ start: { kind: "message", sequence: 7 }, end: { kind: "through", sequence: 9 } });
  });

  it("from a message's menu, starts where the dialog would", () => {
    const early = at(5, said("early"));
    const late = at(15, said("late"));

    expect(forkPointsAt("through", early.sequence, all, [early, late])).toEqual({ end: { kind: "through", sequence: early.sequence } });
    expect(forkPointsAt("before", late.sequence, all, [early, late])).toEqual({ start: { kind: "compaction" }, end: { kind: "before", sequence: late.sequence } });
    expect(forkPointsAt("from", late.sequence, all, [early, late])).toEqual({ start: { kind: "message", sequence: late.sequence } });
  });
});

describe("the messages a fork can be cut at", () => {
  it("are the human's and the agent's from where the conversation began", () => {
    const early = said("before /clear");
    const first = said("first");
    const answer = reply("one");
    const note = event("system_note", "Turn complete");
    const events = [early, first, answer, note];
    const options = { ...all, messages: { from_sequence: first.sequence } };

    expect([...forkableMessages(events, options)]).toEqual([first.sequence, answer.sequence]);
    expect(forkableMessages(events, none).size).toBe(0);
  });

  it("leave out what the agent never took, and list the human's newest first", () => {
    const first = said("first");
    const held = said("never");
    const note = event("system_note", "Message not delivered: a dialog opened first", { not_delivered: held.sequence });
    const second = said("second");
    const answered = said("yes", { kind: "ask_user_question_answer" });

    const points = forkMessages([first, held, note, reply("ok"), second, answered], all);

    expect(points.map((point) => point.text)).toEqual(["second", "first"]);
  });

  it("leave out a message an older server's note says was not taken", () => {
    const first = said("first");
    const held = said("never");
    const note = event("system_note", "Message not delivered: a dialog opened first");

    expect(forkMessages([first, held, note], all).map((point) => point.text)).toEqual(["first"]);
  });

  it("give a compaction command no menu: the compaction stands for it", () => {
    const first = said("first");
    const command = said("/compact keep the tests");

    expect([...forkableMessages([first, command], all)]).toEqual([first.sequence]);
  });

  it("list the compaction between the messages it divides, in place of its command", () => {
    const events = [at(1, said("first")), at(9, said("/compact keep the tests")), at(15, said("after"))];
    const shown = (options: ForkOptions) => forkEndRows(events, options).map((row) => (row.kind === "message" ? row.point.text : "—"));

    expect(shown(all)).toEqual(["after", "—", "first"]);
    expect(shown({ ...all, compaction: { at: "2026-01-01T00:00:10Z", ends: false } })).toEqual(["after", "first"]);
    // Older than every message loaded so far.
    expect(forkEndRows(events.slice(2), all).map((row) => row.kind)).toEqual(["message", "compaction"]);
  });
});

describe("the messages before those held", () => {
  const events = [{ ...said("first held"), sequence: 40 }];
  const from = (sequence: number): ForkOptions => ({ ...all, messages: { from_sequence: sequence } });

  it("are read only while one of them can be forked at", () => {
    expect(olderForkMessages(events, from(1))).toBe(true);
    expect(olderForkMessages(events, from(39))).toBe(true);
    expect(olderForkMessages(events, from(40))).toBe(false);
    expect(olderForkMessages(events, from(41))).toBe(false);
    expect(olderForkMessages(events, none)).toBe(false);
    expect(olderForkMessages([], all)).toBe(false);
  });
});

describe("a fork's notes", () => {
  it("are told apart by their method and stand on their own in the transcript", () => {
    expect(forkNoteKind(origin())).toBe("origin");
    expect(forkNoteKind(event("system_note", "x"))).toBeNull();

    const call = event("tool_call", "Bash", { tool_use_id: "t" });
    const items = buildTranscriptItems([call, origin()]);

    expect(items.map((item) => item.kind)).toEqual(["tool_run", "single"]);
  });

  it("read as the session and, under it, where it was cut", () => {
    expect(forkOriginLines("Forked from “A · B” · up to “go on”")).toEqual({ from: "Forked from “A · B”", detail: "up to “go on”" });
    expect(forkOriginLines("Forked from “A”")).toEqual({ from: "Forked from “A”", detail: null });
  });
});

describe("isSummarizing", () => {
  const summary = () => event("system_note", "The summary.", { method: "waypoint.fork_summary" });

  it("lasts while the session works on a summary that is coming", () => {
    const events = [origin(true), said("/compact")];

    expect(isSummarizing(events, "running")).toBe(true);
    // A restart in between leaves no note, and nothing to wait for.
    expect(isSummarizing(events, "idle")).toBe(false);
  });

  it("ends with the summary, its failure, or a message after the command", () => {
    expect(isSummarizing([origin(true), said("/compact"), summary()], "running")).toBe(false);
    expect(isSummarizing([origin(true), said("/compact"), event("system_note", "no", { method: "waypoint.fork_failed" })], "running")).toBe(false);
    expect(isSummarizing([origin(true), said("/compact"), said("next")], "running")).toBe(false);
    // A later fork's own note says nothing of its source's.
    expect(isSummarizing([origin(true), said("/compact"), origin()], "running")).toBe(false);
  });
});


describe("a message as a row", () => {
  it("reads as one line of plain text", () => {
    expect(oneLine("run `ls`\n\n  twice ")).toBe("run ls twice");
  });

  it("is the same end only with the same cut", () => {
    expect(sameEnd(null, null)).toBe(true);
    expect(sameEnd(null, { kind: "compaction" })).toBe(false);
    expect(sameEnd({ kind: "compaction" }, { kind: "compaction" })).toBe(true);
    expect(sameEnd({ kind: "through", sequence: 1 }, { kind: "through", sequence: 1 })).toBe(true);
    expect(sameEnd({ kind: "through", sequence: 1 }, { kind: "through", sequence: 2 })).toBe(false);
    expect(sameEnd({ kind: "through", sequence: 1 }, { kind: "before", sequence: 1 })).toBe(false);
  });
});
