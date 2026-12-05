import { AGE_SUFFIX, MONTH_DAY, ageOf } from "../age";
import type { ContextWatchSummary, SessionRecord } from "../types";
import { formatRelativeTime } from "../usage";

export type WatchStateId = "held" | "compacting" | "parking" | "lead-gone" | "deferred" | "armed" | "alerted";

// The colour token a state's text takes, after the session lamp's family: muted at rest, working in
// motion, faint when off, warn when the lead cannot be reached.
export type WatchTone = "muted" | "working" | "faint" | "warn";

export interface WatchState {
  id: WatchStateId;
  label: string;
  tone: WatchTone;
  // The threshold an Alerted watch alerted at, as a percent; null in every other state.
  alertedAt: number | null;
}

const LABELS: Record<WatchStateId, string> = {
  held: "Held",
  compacting: "Compacting",
  parking: "Parking",
  "lead-gone": "Lead gone",
  deferred: "Deferred",
  armed: "Armed",
  alerted: "Alerted",
};

// A tie goes to the even percent, as Python's `f"{fraction:.0%}"` does in the backend's alerts.
const TONES: Record<WatchStateId, WatchTone> = {
  armed: "muted",
  deferred: "muted",
  alerted: "working",
  parking: "working",
  compacting: "working",
  held: "faint",
  "lead-gone": "warn",
};

function percent(fraction: number): number {
  const scaled = fraction * 100;
  const floor = Math.floor(scaled);
  return scaled - floor === 0.5 ? floor + (floor % 2) : Math.round(scaled);
}

function state(id: WatchStateId, alertedAt: number | null = null): WatchState {
  return { id, label: LABELS[id], tone: TONES[id], alertedAt };
}

// The one word a watch reads as.
export function watchState(summary: ContextWatchSummary): WatchState {
  if (isHeld(summary)) return state("held");
  if (summary.phase === "compacting") return state("compacting");
  if (summary.phase === "parking") return state("parking");
  if (summary.lead_gone) return state("lead-gone");
  if (summary.phase === "deferred") return state("deferred");
  if (summary.level === "first") return state("alerted", percent(summary.first));
  if (summary.level === "second") return state("alerted", percent(summary.second));
  return state("armed");
}

// "just now", "2m ago", "3h ago", "1d ago", "2w ago", then the date. A time a little ahead
// of the server's clock reads as just now.
export function agoShort(iso: string, now: number): string | null {
  const at = Date.parse(iso);
  if (!Number.isFinite(at)) return null;
  const age = ageOf(Math.round((now - at) / 1000));
  switch (age.unit) {
    case "now":
      return "just now";
    case "date":
      return MONTH_DAY.format(at);
    default:
      return `${age.count}${AGE_SUFFIX[age.unit]} ago`;
  }
}

// "12 seconds ago", "2 minutes ago", "yesterday". `now` is read when a surface last ticked, so a
// time after it is the present, not the future.
function agoLong(iso: string, now: number): string | null {
  const at = Date.parse(iso);
  return Number.isFinite(at) ? formatRelativeTime(iso, Math.max(now, at)) : null;
}

function thresholds(summary: ContextWatchSummary): string {
  return `${percent(summary.first)}% and ${percent(summary.second)}%`;
}

export interface WatchOverview {
  state: WatchState;
  // What follows the state word; null where the word stands alone.
  tail: string | null;
}

export function watchOverview(summary: ContextWatchSummary, now: number): WatchOverview {
  const current = watchState(summary);
  switch (current.id) {
    case "armed":
      return { state: current, tail: `alerts at ${thresholds(summary)}` };
    case "alerted": {
      const ago = summary.alerted_at ? agoShort(summary.alerted_at, now) : null;
      return { state: current, tail: ago ? `at ${current.alertedAt}% · ${ago}` : `at ${current.alertedAt}%` };
    }
    case "deferred":
      return { state: current, tail: "until it stops" };
    case "parking":
      return { state: current, tail: "for compaction" };
    case "held":
      return { state: current, tail: "alerts off" };
    case "lead-gone":
      return { state: current, tail: "alerts not delivered" };
    case "compacting":
      return { state: current, tail: null };
  }
}

export interface WatchDetail {
  state: WatchState;
  // The state as a line: the word, and for Alerted, Deferred and Parking what it is at or for.
  line: string;
  // When the alert went out, beside an Alerted state.
  when: string | null;
  // What is happening, in a sentence; null while armed.
  gloss: string | null;
  alertsAt: string;
  // When the last alert went out, for any state but Alerted.
  lastAlert: string | null;
  notes: string | null;
  // The names of the prompt texts the watch overrides.
  prompts: string[];
}

function gloss(current: WatchState, summary: ContextWatchSummary): string | null {
  switch (current.id) {
    case "armed":
      return null;
    case "alerted":
      return "Waiting on the lead.";
    case "deferred":
      return "Waiting for a natural stop.";
    case "parking":
      return "Waiting for it to stop at a checkpoint.";
    case "compacting":
      return summary.pair_running ? "Compacting, then grounding." : "Waiting for the context to drop.";
    case "held":
      return "Alerts are off until released.";
    case "lead-gone":
      return "Alerts wait until the lead returns or another is set.";
  }
}

function stateLine(current: WatchState, overview: WatchOverview): string {
  switch (current.id) {
    case "alerted":
      return `${current.label} at ${current.alertedAt}%`;
    case "deferred":
    case "parking":
      return `${current.label} ${overview.tail}`;
    default:
      return current.label;
  }
}

export function watchDetail(summary: ContextWatchSummary, now: number): WatchDetail {
  const overview = watchOverview(summary, now);
  const current = overview.state;
  const alerted = current.id === "alerted";
  const last = summary.alerted_at ? agoLong(summary.alerted_at, now) : null;
  return {
    state: current,
    line: stateLine(current, overview),
    when: alerted ? last : null,
    gloss: gloss(current, summary),
    alertsAt: thresholds(summary),
    lastAlert: alerted ? null : last,
    notes: summary.handoff || null,
    prompts: summary.overrides ?? [],
  };
}

export function isHeld(summary: ContextWatchSummary): boolean {
  return summary.phase === "user-held";
}

export interface HoldAction {
  action: "hold" | "release";
  label: "Hold" | "Release";
  // The backend refuses a hold while a compaction is being sent; a release is never refused.
  disabled: boolean;
}

export function holdAction(summary: ContextWatchSummary): HoldAction {
  return isHeld(summary)
    ? { action: "release", label: "Release", disabled: false }
    : { action: "hold", label: "Hold", disabled: Boolean(summary.pair_running) };
}

export interface WatchMark {
  // Where on the bar, 0 to 100.
  at: number;
  state: "ahead" | "crossed" | "quiet";
}

// The two thresholds on the context bar, for a fill from 0 to 1 that is compared unrounded, as
// the backend compares it. None where the fill is unknown.
export function thresholdMarks(summary: ContextWatchSummary, fraction: number | null): WatchMark[] {
  if (fraction === null) return [];
  const quiet = isHeld(summary) || Boolean(summary.lead_gone);
  return [summary.first, summary.second].map((threshold) => ({
    at: percent(threshold),
    state: quiet ? "quiet" : fraction >= threshold ? "crossed" : "ahead",
  }));
}

// What the session list says about the lead.
export type LeadLookup = { kind: "unknown" } | { kind: "found"; title: string } | { kind: "missing" };

// Whether the lead is outside the live feed, which lists live and pinned sessions only, so
// it has to be read by id. The watched session, as its own lead, is never read.
export function leadNeedsRead(sessions: readonly SessionRecord[] | null, leadId: string, sessionId: string | null): boolean {
  return leadId !== sessionId && sessions !== null && !sessions.some((session) => session.id === leadId);
}

// The lead among the sessions the feed holds, else among the ones read by id.
// `fetched` maps an id read by id to its record, or to null where none exists.
export function lookupLead(
  sessions: readonly SessionRecord[] | null,
  leadId: string,
  fetched: ReadonlyMap<string, SessionRecord | null>,
): LeadLookup {
  if (sessions === null) return { kind: "unknown" };
  const live = sessions.find((session) => session.id === leadId);
  if (live) return { kind: "found", title: live.title };
  const read = fetched.get(leadId);
  if (read === undefined) return { kind: "unknown" };
  return read ? { kind: "found", title: read.title } : { kind: "missing" };
}

export interface LeadLine {
  title: string;
  // The title is the lead's id, a machine string, for a lead that was deleted, is not yet read,
  // or has no title.
  machine: boolean;
  // Why alerts do not reach the lead: it exited, or it no longer exists.
  suffix: "exited" | "deleted" | null;
}

// `sessionId` is the watched session: it can be its own lead.
export function leadLine(summary: ContextWatchSummary, lookup: LeadLookup, sessionId: string | null): LeadLine {
  if (summary.lead_id === sessionId) return { title: "This session", machine: false, suffix: summary.lead_gone ? "exited" : null };
  const id = { title: summary.lead_id, machine: true };
  if (lookup.kind === "missing") return { ...id, suffix: "deleted" };
  if (lookup.kind === "unknown") return { ...id, suffix: null };
  const title = lookup.title.trim();
  return { ...(title ? { title, machine: false } : id), suffix: summary.lead_gone ? "exited" : null };
}
