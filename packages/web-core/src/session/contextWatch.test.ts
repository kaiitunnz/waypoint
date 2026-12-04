import { describe, expect, it } from "vitest";

import type { ContextWatchSummary, SessionContextUsage, SessionRecord } from "../types";
import {
  agoLong,
  agoShort,
  canHold,
  isHeld,
  leadLine,
  lookupLead,
  thresholdMarks,
  watchDetail,
  watchOverview,
  watchState,
} from "./contextWatch";

const NOW = Date.parse("2026-01-01T12:00:00Z");
const ago = (ms: number) => new Date(NOW - ms).toISOString();
const MINUTE = 60_000;

const summary = (patch: Partial<ContextWatchSummary> = {}): ContextWatchSummary => ({
  lead_id: "lead-1",
  first: 0.6,
  second: 0.7,
  phase: "normal",
  level: "armed",
  ...patch,
});

const usage = (usedTokens: number, patch: Partial<SessionContextUsage> = {}): SessionContextUsage => ({
  used_tokens: usedTokens,
  context_window_tokens: 1000,
  updated_at: "2026-01-01T00:00:00Z",
  source: "claude_code",
  ...patch,
});

const record = (id: string, title: string) => ({ id, title }) as SessionRecord;

describe("watchState", () => {
  it("reads the cycle's level when nothing else applies", () => {
    expect(watchState(summary())).toMatchObject({ id: "armed", label: "Armed", warn: false, alertedAt: null });
    expect(watchState(summary({ level: "first" }))).toMatchObject({ id: "alerted", label: "Alerted", alertedAt: 60 });
    expect(watchState(summary({ level: "second" }))).toMatchObject({ id: "alerted", alertedAt: 70 });
  });

  it("rounds a threshold to a whole percent", () => {
    expect(watchState(summary({ level: "first", first: 0.585 })).alertedAt).toBe(59);
    expect(watchState(summary({ level: "second", second: 0.7000000001 })).alertedAt).toBe(70);
  });

  it("names the lead's decision before anything else", () => {
    expect(watchState(summary({ phase: "user-held", level: "second", lead_gone: true })).id).toBe("held");
    expect(watchState(summary({ phase: "compacting", level: "first", lead_gone: true })).id).toBe("compacting");
    expect(watchState(summary({ phase: "parking", level: "first", lead_gone: true })).id).toBe("parking");
  });

  it("puts a lost lead over a deferral and the level, in warn", () => {
    expect(watchState(summary({ lead_gone: true, phase: "deferred", level: "first" }))).toMatchObject({
      id: "lead-gone",
      label: "Lead gone",
      warn: true,
    });
    expect(watchState(summary({ lead_gone: true, level: "second" })).id).toBe("lead-gone");
  });

  it("puts a deferral over the level", () => {
    expect(watchState(summary({ phase: "deferred", level: "second" })).id).toBe("deferred");
  });

  it("is warn only for a lost lead", () => {
    const states = [
      summary({ phase: "user-held" }),
      summary({ phase: "compacting" }),
      summary({ phase: "parking" }),
      summary({ phase: "deferred" }),
      summary({ level: "first" }),
      summary(),
    ].map((value) => watchState(value).warn);
    expect(states).toEqual([false, false, false, false, false, false]);
  });
});

describe("ago", () => {
  it("is terse in the Overview", () => {
    expect(agoShort(ago(5_000), NOW)).toBe("just now");
    expect(agoShort(ago(2 * MINUTE), NOW)).toBe("2m ago");
    expect(agoShort(ago(3 * 60 * MINUTE), NOW)).toBe("3h ago");
    expect(agoShort(ago(26 * 60 * MINUTE), NOW)).toBe("1d ago");
  });

  it("is in words in the popover", () => {
    expect(agoLong(ago(0), NOW)).toBe("now");
    expect(agoLong(ago(12_000), NOW)).toBe("12 seconds ago");
    expect(agoLong(ago(2 * MINUTE), NOW)).toBe("2 minutes ago");
    expect(agoLong(ago(60 * MINUTE), NOW)).toBe("1 hour ago");
    expect(agoLong(ago(48 * 60 * MINUTE), NOW)).toBe("2 days ago");
  });

  it("reads a time ahead of the server's clock as now", () => {
    expect(agoShort(ago(-30_000), NOW)).toBe("just now");
    expect(agoLong(ago(-30_000), NOW)).toBe("now");
  });

  it("says nothing of a time it cannot read", () => {
    expect(agoShort("later", NOW)).toBeNull();
    expect(agoLong("later", NOW)).toBeNull();
  });
});

describe("watchOverview", () => {
  const tail = (patch: Partial<ContextWatchSummary>) => watchOverview(summary(patch), NOW).tail;

  it("spells out the thresholds while armed", () => {
    expect(tail({})).toBe("alerts at 60% and 70%");
    expect(tail({ first: 0.5, second: 0.85 })).toBe("alerts at 50% and 85%");
  });

  it("gives the threshold and the time of an alert", () => {
    expect(tail({ level: "first", alerted_at: ago(2 * MINUTE) })).toBe("at 60% · 2m ago");
    expect(tail({ level: "second", alerted_at: ago(3 * MINUTE) })).toBe("at 70% · 3m ago");
  });

  it("gives only the threshold when no alert time is recorded", () => {
    expect(tail({ level: "first", alerted_at: null })).toBe("at 60%");
    expect(tail({ level: "first", alerted_at: "not a time" })).toBe("at 60%");
  });

  it("gives each other state its short tail, and a compaction none", () => {
    expect(tail({ phase: "deferred" })).toBe("until it stops");
    expect(tail({ phase: "parking" })).toBe("for compaction");
    expect(tail({ phase: "user-held" })).toBe("alerts off");
    expect(tail({ lead_gone: true })).toBe("alerts not delivered");
    expect(tail({ phase: "compacting" })).toBeNull();
  });
});

describe("watchDetail", () => {
  const detail = (patch: Partial<ContextWatchSummary>) => watchDetail(summary(patch), NOW);

  it("has no gloss while armed and lists the thresholds", () => {
    expect(detail({})).toMatchObject({ line: "Armed", gloss: null, alertsAt: "60% and 70%", when: null });
  });

  it("puts the time of an alert beside the Alerted state and not in the last-alert line", () => {
    const alerted = detail({ level: "first", alerted_at: ago(2 * MINUTE) });
    expect(alerted).toMatchObject({
      line: "Alerted at 60%",
      when: "2 minutes ago",
      gloss: "Waiting on the lead.",
      lastAlert: null,
    });
  });

  it("gives any other state its last alert, once there has been one", () => {
    expect(detail({ phase: "deferred", alerted_at: ago(9 * MINUTE) })).toMatchObject({
      gloss: "Waiting for a natural stop.",
      line: "Deferred until it stops",
      lastAlert: "9 minutes ago",
      when: null,
    });
    expect(detail({ phase: "deferred" }).lastAlert).toBeNull();
  });

  it("carries what a deferral or a park is waiting for in the state line, and nothing in the others", () => {
    expect(detail({ phase: "parking" }).line).toBe("Parking for compaction");
    expect(detail({ level: "second" }).line).toBe("Alerted at 70%");
    expect(detail({ phase: "compacting" }).line).toBe("Compacting");
    expect(detail({ phase: "user-held" }).line).toBe("Held");
    expect(detail({ lead_gone: true }).line).toBe("Lead gone");
  });

  it("explains each state", () => {
    expect(detail({ phase: "parking" }).gloss).toBe("Waiting for it to stop at a checkpoint.");
    expect(detail({ phase: "user-held" }).gloss).toBe("Alerts are off until released.");
    expect(detail({ lead_gone: true }).gloss).toBe("Alerts are not delivered until a new lead is set.");
  });

  it("tells a compaction being sent from one waiting for the context to drop", () => {
    expect(detail({ phase: "compacting", pair_running: true }).gloss).toBe("Compacting, then grounding.");
    expect(detail({ phase: "compacting", pair_running: false }).gloss).toBe("Waiting for the context to drop.");
  });

  it("lists the notes path and the overridden prompts only when there are any", () => {
    expect(detail({})).toMatchObject({ notes: null, prompts: [] });
    expect(detail({ handoff: "", overrides: undefined })).toMatchObject({ notes: null, prompts: [] });
    expect(detail({ handoff: "notes/handoff.md", overrides: ["alert", "grounding"] })).toMatchObject({
      notes: "notes/handoff.md",
      prompts: ["alert", "grounding"],
    });
  });
});

describe("holding", () => {
  it("disables a hold only while a pair is running", () => {
    expect(canHold(summary())).toBe(true);
    expect(canHold(summary({ phase: "compacting", pair_running: false }))).toBe(true);
    expect(canHold(summary({ phase: "compacting", pair_running: true }))).toBe(false);
    expect(canHold(summary({ phase: "user-held", pair_running: true }))).toBe(false);
  });

  it("is held in the user-held phase alone", () => {
    expect(isHeld(summary({ phase: "user-held" }))).toBe(true);
    expect(isHeld(summary({ phase: "deferred" }))).toBe(false);
  });
});

describe("thresholdMarks", () => {
  it("marks both thresholds, bright once the reading has reached them", () => {
    expect(thresholdMarks(summary(), usage(450)).map((mark) => [mark.at, mark.state])).toEqual([
      [60, "ahead"],
      [70, "ahead"],
    ]);
    expect(thresholdMarks(summary(), usage(630)).map((mark) => mark.state)).toEqual(["crossed", "ahead"]);
    expect(thresholdMarks(summary(), usage(720)).map((mark) => mark.state)).toEqual(["crossed", "crossed"]);
  });

  it("compares the whole reading, not the rounded percent the bar shows", () => {
    expect(thresholdMarks(summary(), usage(596)).map((mark) => mark.state)).toEqual(["ahead", "ahead"]);
    expect(thresholdMarks(summary(), usage(600)).map((mark) => mark.state)).toEqual(["crossed", "ahead"]);
  });

  it("labels each mark with its threshold", () => {
    expect(thresholdMarks(summary({ first: 0.5, second: 0.85 }), usage(100)).map((mark) => mark.label)).toEqual([
      "Alert at 50%",
      "Alert at 85%",
    ]);
  });

  it("quiets the marks while held or without a lead", () => {
    expect(thresholdMarks(summary({ phase: "user-held" }), usage(630)).map((mark) => mark.state)).toEqual([
      "quiet",
      "quiet",
    ]);
    expect(thresholdMarks(summary({ lead_gone: true }), usage(630)).map((mark) => mark.state)).toEqual([
      "quiet",
      "quiet",
    ]);
  });

  it("draws none where the fill is unknown", () => {
    expect(thresholdMarks(summary(), null)).toEqual([]);
    expect(thresholdMarks(summary(), usage(0))).toEqual([]);
    expect(thresholdMarks(summary(), usage(500, { context_window_tokens: null }))).toEqual([]);
    expect(thresholdMarks(summary(), usage(500, { context_window_tokens: 0 }))).toEqual([]);
  });
});

describe("lead lookup", () => {
  const none = new Map<string, SessionRecord | null>();

  it("is unknown until the feed has loaded", () => {
    expect(lookupLead(null, "lead-1", none)).toEqual({ kind: "unknown" });
  });

  it("finds a lead in the feed, which wins over a stale read", () => {
    const fetched = new Map<string, SessionRecord | null>([["lead-1", record("lead-1", "Old title")]]);
    expect(lookupLead([record("lead-1", "Backend lead")], "lead-1", fetched)).toEqual({
      kind: "found",
      title: "Backend lead",
    });
  });

  it("reads a lead outside the feed by id: an exited one exists, a deleted one does not", () => {
    const feed = [record("other", "Other")];
    expect(lookupLead(feed, "lead-1", none)).toEqual({ kind: "unknown" });
    expect(lookupLead(feed, "lead-1", new Map([["lead-1", record("lead-1", "Exited lead")]]))).toEqual({
      kind: "found",
      title: "Exited lead",
    });
    expect(lookupLead(feed, "lead-1", new Map([["lead-1", null]]))).toEqual({ kind: "missing" });
  });
});

describe("leadLine", () => {
  it("shows the title of a lead that is there", () => {
    expect(leadLine(summary(), { kind: "found", title: "Backend lead" })).toEqual({ title: "Backend lead", suffix: null });
  });

  it("marks a lead that exited, and one that was deleted", () => {
    expect(leadLine(summary({ lead_gone: true }), { kind: "found", title: "Backend lead" })).toEqual({
      title: "Backend lead",
      suffix: "exited",
    });
    expect(leadLine(summary({ lead_gone: true }), { kind: "missing" })).toEqual({ title: "lead-1", suffix: "deleted" });
  });

  it("shows the id, and no wrong word, until the lead is known", () => {
    expect(leadLine(summary({ lead_gone: true }), { kind: "unknown" })).toEqual({ title: "lead-1", suffix: null });
  });

  it("falls back to the id for an untitled lead", () => {
    expect(leadLine(summary(), { kind: "found", title: "  " })).toEqual({ title: "lead-1", suffix: null });
  });
});
