import type { ContextWatchSummary, SessionContextUsage, SessionRecord } from "../types";

export type WatchStateId = "held" | "compacting" | "parking" | "lead-gone" | "deferred" | "armed" | "alerted";

export interface WatchState {
  id: WatchStateId;
  label: string;
  // The lead cannot be reached: the one state drawn in the warning colour.
  warn: boolean;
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

function percent(fraction: number): number {
  return Math.round(fraction * 100);
}

function state(id: WatchStateId, alertedAt: number | null = null): WatchState {
  return { id, label: LABELS[id], warn: id === "lead-gone", alertedAt };
}

// The one word a watch reads as. What the lead decided outranks what the backend
// can deliver, which outranks the cycle's level.
export function watchState(summary: ContextWatchSummary): WatchState {
  if (summary.phase === "user-held") return state("held");
  if (summary.phase === "compacting") return state("compacting");
  if (summary.phase === "parking") return state("parking");
  if (summary.lead_gone) return state("lead-gone");
  if (summary.phase === "deferred") return state("deferred");
  if (summary.level === "first") return state("alerted", percent(summary.first));
  if (summary.level === "second") return state("alerted", percent(summary.second));
  return state("armed");
}

const SECOND_MS = 1000;
const MINUTE_MS = 60 * SECOND_MS;
const HOUR_MS = 60 * MINUTE_MS;
const DAY_MS = 24 * HOUR_MS;

const AGO = new Intl.RelativeTimeFormat("en", { numeric: "auto" });

function ageMs(iso: string, now: number): number | null {
  const at = Date.parse(iso);
  // A time a little ahead of the server's clock reads as now.
  return Number.isFinite(at) ? Math.max(0, now - at) : null;
}

// "just now", "2m ago", "3h ago", "1d ago".
export function agoShort(iso: string, now: number): string | null {
  const age = ageMs(iso, now);
  if (age === null) return null;
  if (age < MINUTE_MS) return "just now";
  if (age < HOUR_MS) return `${Math.round(age / MINUTE_MS)}m ago`;
  if (age < DAY_MS) return `${Math.round(age / HOUR_MS)}h ago`;
  return `${Math.round(age / DAY_MS)}d ago`;
}

// "now", "2 minutes ago", "3 hours ago", "yesterday".
export function agoLong(iso: string, now: number): string | null {
  const age = ageMs(iso, now);
  if (age === null) return null;
  if (age < MINUTE_MS) return AGO.format(-Math.round(age / SECOND_MS), "second");
  if (age < HOUR_MS) return AGO.format(-Math.round(age / MINUTE_MS), "minute");
  if (age < DAY_MS) return AGO.format(-Math.round(age / HOUR_MS), "hour");
  return AGO.format(-Math.round(age / DAY_MS), "day");
}

function thresholds(summary: ContextWatchSummary): string {
  return `${percent(summary.first)}% and ${percent(summary.second)}%`;
}

export interface WatchOverview {
  state: WatchState;
  // What follows the state word; null where the word stands alone.
  tail: string | null;
}

// The Overview's row: one word and a short tail.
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
      return "Alerts are not delivered until a new lead is set.";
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

// The popover's block.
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

// A hold is refused while a compaction is being sent.
export function canHold(summary: ContextWatchSummary): boolean {
  return !summary.pair_running;
}

export function isHeld(summary: ContextWatchSummary): boolean {
  return summary.phase === "user-held";
}

export interface WatchMark {
  // Where on the bar, 0 to 100.
  at: number;
  state: "ahead" | "crossed" | "quiet";
  label: string;
}

// The two thresholds on the context bar. None where the fill is unknown. The
// reading is compared whole, as the backend does, not as the rounded percent
// the bar shows.
export function thresholdMarks(summary: ContextWatchSummary, usage: SessionContextUsage | null): WatchMark[] {
  const window = usage?.context_window_tokens;
  if (!usage || !window || window <= 0 || usage.used_tokens <= 0) return [];
  const fraction = usage.used_tokens / window;
  const quiet = isHeld(summary) || Boolean(summary.lead_gone);
  return [summary.first, summary.second].map((threshold) => ({
    at: percent(threshold),
    state: quiet ? "quiet" : fraction >= threshold ? "crossed" : "ahead",
    label: `Alert at ${percent(threshold)}%`,
  }));
}

// What the session list says about the lead.
export type LeadLookup = { kind: "unknown" } | { kind: "found"; title: string } | { kind: "missing" };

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
  // Why alerts do not reach the lead: it exited, or it no longer exists.
  suffix: "exited" | "deleted" | null;
}

export function leadLine(summary: ContextWatchSummary, lookup: LeadLookup): LeadLine {
  if (lookup.kind === "missing") return { title: summary.lead_id, suffix: "deleted" };
  if (lookup.kind === "unknown") return { title: summary.lead_id, suffix: null };
  return { title: lookup.title.trim() || summary.lead_id, suffix: summary.lead_gone ? "exited" : null };
}
