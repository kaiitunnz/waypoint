import { describe, expect, it } from "vitest";

import type { ContextWatchSummary, SessionContextUsage, SessionRecord } from "../types";
import {
  agoShort,
  holdAction,
  isHeld,
  leadLine,
  leadNeedsRead,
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

  it("puts a hold, a compaction and a park before everything else", () => {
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

describe("agoShort", () => {
  const SECOND = 1000;
  const HOUR = 60 * MINUTE;
  const DAY = 24 * HOUR;
  const at = (ms: number) => agoShort(ago(ms), NOW);

  it("is terse in the Overview", () => {
    expect(at(5 * SECOND)).toBe("just now");
    expect(at(2 * MINUTE)).toBe("2m ago");
    expect(at(3 * HOUR)).toBe("3h ago");
    expect(at(26 * HOUR)).toBe("1d ago");
    expect(at(10 * DAY)).toBe("1w ago");
  });

  it("rounds to the nearest unit and promotes at the edges", () => {
    expect(at(44 * SECOND)).toBe("just now");
    expect(at(45 * SECOND)).toBe("1m ago");
    expect(at(89 * SECOND)).toBe("1m ago");
    expect(at(90 * SECOND)).toBe("2m ago");
    expect(at(59 * MINUTE + 29 * SECOND)).toBe("59m ago");
    expect(at(59 * MINUTE + 30 * SECOND)).toBe("1h ago");
    expect(at(23 * HOUR + 29 * MINUTE)).toBe("23h ago");
    expect(at(23 * HOUR + 30 * MINUTE)).toBe("1d ago");
    expect(at(36 * HOUR)).toBe("2d ago");
  });

  it("gives a date once it is weeks old", () => {
    expect(at(60 * DAY)).toMatch(/^[A-Z][a-z]{2} \d{1,2}$/);
  });

  it("reads a time ahead of the server's clock as just now", () => {
    expect(at(-30 * SECOND)).toBe("just now");
  });

  it("says nothing of a time it cannot read", () => {
    expect(agoShort("later", NOW)).toBeNull();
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

  it("gives any state but Alerted its last alert, once there has been one", () => {
    const states: Partial<ContextWatchSummary>[] = [
      { level: "armed" },
      { phase: "deferred" },
      { phase: "parking" },
      { phase: "compacting" },
      { phase: "user-held" },
      { lead_gone: true },
    ];
    for (const patch of states) {
      expect(detail({ ...patch, alerted_at: ago(9 * MINUTE) })).toMatchObject({ lastAlert: "9 minutes ago", when: null });
      expect(detail(patch).lastAlert).toBeNull();
    }
    expect(detail({ phase: "deferred", alerted_at: ago(9 * MINUTE) }).line).toBe("Deferred until it stops");
  });

  it("reads an alert time after the surface's clock as now, not as the future", () => {
    const ahead = new Date(NOW + 20_000).toISOString();
    expect(detail({ level: "first", alerted_at: ahead })).toMatchObject({ when: "now", lastAlert: null });
    expect(detail({ phase: "deferred", alerted_at: ahead }).lastAlert).toBe("now");
  });

  it("says nothing of an alert time it cannot read", () => {
    expect(detail({ level: "first", alerted_at: "not a time" })).toMatchObject({ when: null, lastAlert: null });
    expect(detail({ phase: "deferred", alerted_at: "not a time" }).lastAlert).toBeNull();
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
  it("offers Hold, disabled only while a pair is running", () => {
    expect(holdAction(summary())).toEqual({ action: "hold", label: "Hold", disabled: false });
    expect(holdAction(summary({ phase: "compacting", pair_running: false }))).toEqual({ action: "hold", label: "Hold", disabled: false });
    expect(holdAction(summary({ phase: "compacting", pair_running: true }))).toEqual({ action: "hold", label: "Hold", disabled: true });
    expect(holdAction(summary({ pair_running: true, lead_gone: true }))).toEqual({ action: "hold", label: "Hold", disabled: true });
  });

  it("offers Release while held, and never blocks it", () => {
    expect(holdAction(summary({ phase: "user-held" }))).toEqual({ action: "release", label: "Release", disabled: false });
    expect(holdAction(summary({ phase: "user-held", pair_running: true }))).toEqual({ action: "release", label: "Release", disabled: false });
  });

  it("is held in the user-held phase alone", () => {
    expect(isHeld(summary({ phase: "user-held" }))).toBe(true);
    for (const phase of ["normal", "deferred", "parking", "compacting"] as const) expect(isHeld(summary({ phase }))).toBe(false);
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

  it("puts each mark at its threshold, rounded to a whole percent", () => {
    expect(thresholdMarks(summary({ first: 0.5, second: 0.85 }), usage(100)).map((mark) => mark.at)).toEqual([50, 85]);
    expect(thresholdMarks(summary({ first: 0.604, second: 0.606 }), usage(100)).map((mark) => mark.at)).toEqual([60, 61]);
  });

  it("keeps the marks lit while a compaction or a deferral is under way", () => {
    for (const phase of ["compacting", "parking", "deferred"] as const) {
      expect(thresholdMarks(summary({ phase }), usage(630)).map((mark) => mark.state)).toEqual(["crossed", "ahead"]);
    }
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

  it("is unknown until the feed has loaded, whatever was read", () => {
    expect(lookupLead(null, "lead-1", none)).toEqual({ kind: "unknown" });
    expect(lookupLead(null, "lead-1", new Map([["lead-1", record("lead-1", "Read")]]))).toEqual({ kind: "unknown" });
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

  it("needs a read only for a lead the loaded feed does not list", () => {
    expect(leadNeedsRead(null, "lead-1")).toBe(false);
    expect(leadNeedsRead([record("lead-1", "Lead")], "lead-1")).toBe(false);
    expect(leadNeedsRead([record("other", "Other")], "lead-1")).toBe(true);
  });
});

describe("leadLine", () => {
  it("shows the title of a lead that is there", () => {
    expect(leadLine(summary(), { kind: "found", title: "Backend lead" })).toEqual({
      title: "Backend lead",
      machine: false,
      suffix: null,
    });
  });

  it("marks a lead that exited, and one that was deleted, which can only be named by its id", () => {
    expect(leadLine(summary({ lead_gone: true }), { kind: "found", title: "Backend lead" })).toEqual({
      title: "Backend lead",
      machine: false,
      suffix: "exited",
    });
    expect(leadLine(summary({ lead_gone: true }), { kind: "missing" })).toEqual({ title: "lead-1", machine: true, suffix: "deleted" });
    expect(leadLine(summary(), { kind: "missing" })).toEqual({ title: "lead-1", machine: true, suffix: "deleted" });
  });

  it("shows the id, and no wrong word, until the lead is known", () => {
    expect(leadLine(summary({ lead_gone: true }), { kind: "unknown" })).toEqual({ title: "lead-1", machine: true, suffix: null });
  });

  it("falls back to the id for an untitled lead, but not for a title that is the same text", () => {
    expect(leadLine(summary(), { kind: "found", title: "  " })).toEqual({ title: "lead-1", machine: true, suffix: null });
    expect(leadLine(summary(), { kind: "found", title: "lead-1" })).toEqual({ title: "lead-1", machine: false, suffix: null });
  });
});
