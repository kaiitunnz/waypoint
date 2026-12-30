import { describe, expect, it } from "vitest";

import type { EventKind, EventRecord, ForkOptions } from "../types";
import {
  defaultForkStart,
  forkEndRows,
  forkMessages,
  forkNoteKind,
  forkOriginLines,
  forkPoints,
  forkPointsAt,
  forkStartChoices,
  forkableMessages,
  isSummarizing,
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
    expect(forkStartChoices(all, null, events)).toEqual(["beginning", "compaction", "summary"]);
    expect(defaultForkStart(all, { kind: "through", sequence: after.sequence }, events)).toBe("compaction");
    expect(defaultForkStart(all, { kind: "compaction" }, events)).toBe("compaction");
    expect(forkStartChoices(all, { kind: "through", sequence: before.sequence }, events)).toEqual(["beginning", "summary"]);
    expect(defaultForkStart(all, { kind: "before", sequence: before.sequence }, events)).toBe("beginning");
  });

  it("is the beginning alone where the session offers nothing else", () => {
    expect(forkStartChoices(none, null, events)).toEqual(["beginning"]);
    expect(forkStartChoices(null, null, events)).toEqual(["beginning"]);
  });
});

describe("what a fork asks for", () => {
  it("sends nothing for everything, else its start and end", () => {
    expect(forkPoints("beginning", null, all)).toBeUndefined();
    expect(forkPoints("compaction", { kind: "compaction" }, all)).toEqual({ start: { kind: "compaction" }, end: { kind: "compaction" } });
    expect(forkPoints("summary", null, all, " the tests ")).toEqual({ start: { kind: "summary", focus: "the tests" } });
    expect(forkPoints("summary", null, { ...all, summary: { focus: false } }, "x")).toEqual({ start: { kind: "summary", focus: "" } });
  });

  it("from a message's menu, starts where the dialog would", () => {
    const early = at(5, said("early"));
    const late = at(15, said("late"));

    expect(forkPointsAt("through", early.sequence, all, [early, late])).toEqual({ end: { kind: "through", sequence: early.sequence } });
    expect(forkPointsAt("before", late.sequence, all, [early, late])).toEqual({ start: { kind: "compaction" }, end: { kind: "before", sequence: late.sequence } });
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

  it("list the compaction between the messages it divides, in place of its command", () => {
    const events = [at(1, said("first")), at(9, said("/compact keep the tests")), at(15, said("after"))];
    const shown = (options: ForkOptions) => forkEndRows(events, options).map((row) => (row.kind === "message" ? row.point.text : "—"));

    expect(shown(all)).toEqual(["after", "—", "first"]);
    expect(shown({ ...all, compaction: { at: "2026-01-01T00:00:10Z", ends: false } })).toEqual(["after", "first"]);
    // Older than every message loaded so far.
    expect(forkEndRows(events.slice(2), all).map((row) => row.kind)).toEqual(["message", "compaction"]);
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
