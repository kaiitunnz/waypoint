import { describe, expect, it } from "vitest";

import type { EventKind, EventRecord, ForkOptions } from "../types";
import { defaultForkChoice, forkChoices, forkMessages, forkNoteKind, forkOriginLines, forkableMessages, isSummarizing } from "./fork";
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

const all: ForkOptions = { through: { from_sequence: 1 }, compaction: { at: null }, summary: { focus: true } };
const none: ForkOptions = { through: null, compaction: null, summary: null };

describe("forkChoices", () => {
  it("lists what the session offers between everything and nothing", () => {
    expect(forkChoices(all)).toEqual(["everything", "through", "compaction", "summary", "nothing"]);
    expect(forkChoices({ ...none, summary: { focus: false } })).toEqual(["everything", "summary", "nothing"]);
    expect(forkChoices(null)).toEqual(["everything", "nothing"]);
  });

  it("selects the last compaction where there is one, else everything", () => {
    expect(defaultForkChoice(all)).toBe("compaction");
    expect(defaultForkChoice(none)).toBe("everything");
    expect(defaultForkChoice(null)).toBe("everything");
  });
});

describe("the messages a fork can be cut at", () => {
  it("are the human's and the agent's from where the conversation began", () => {
    const early = said("before /clear");
    const first = said("first");
    const answer = reply("one");
    const note = event("system_note", "Turn complete");
    const events = [early, first, answer, note];
    const options = { ...all, through: { from_sequence: first.sequence } };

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
