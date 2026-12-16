import { humaniseBackend, type BackendCatalog } from "./backends";
import { isIdle, isRecurring } from "./recurrence";
import { serverNow } from "./serverClock";
import type {
  BoardChannel,
  MessageSchedule,
  ProviderUsageStatus,
  ScheduledSession,
  UsageDashboardBucket,
  UsageWindow,
} from "./types";
import {
  rateLimitUsageTone,
  rateLimitWindowPercent,
  usageTone,
  type UsageTone,
} from "./usage";

// ─── Account windows ───

// The account's own windows: the short one, shorter than a day, the weekly one and the monthly one.
export type UsageWindowKind = "short" | "weekly" | "monthly";

const DAY_MINUTES = 24 * 60;
const WEEK_MINUTES = 7 * DAY_MINUTES;
const MONTH_MINUTES = 30 * DAY_MINUTES;
const WINDOW_ORDER: Record<UsageWindowKind, number> = { short: 0, weekly: 1, monthly: 2 };

type WindowSource = { snapshot: { windows: UsageWindow[] } };

const labelMinutes = (label: string): number | null => {
  const match = /^(\d+)\s*([hm])$/i.exec(label.trim());
  const minutes = match ? Number(match[1]) * (match[2].toLowerCase() === "h" ? 60 : 1) : 0;
  return minutes > 0 ? minutes : null;
};

// A window can report no minutes; its label then names the length.
function windowMinutes(window: UsageWindow): number | null {
  const minutes = window.window_minutes;
  if (typeof minutes === "number" && Number.isFinite(minutes) && minutes > 0) return minutes;
  return labelMinutes(window.label || "");
}

const isShort = (minutes: number | null): minutes is number => minutes !== null && minutes < DAY_MINUTES;

const lengthParts = (minutes: number): [number, "h" | "m"] =>
  minutes % 60 === 0 ? [minutes / 60, "h"] : [Math.round(minutes), "m"];

// A window limited to a model or a feature is never the account's own, wherever it sits in the list.
export function findUsageWindow(bucket: WindowSource, kind: UsageWindowKind): UsageWindow | null {
  return (
    bucket.snapshot.windows.find((window) => {
      if (window.scope) return false;
      if (kind === "short") return isShort(windowMinutes(window));
      const label = (window.label || "").toLowerCase();
      if (kind === "weekly") {
        return label.includes("week") || label.includes("7d") || window.window_minutes === WEEK_MINUTES;
      }
      return label.includes("month") || label.includes("30d") || window.window_minutes === MONTH_MINUTES;
    }) ?? null
  );
}

// The short window named by its length ("5h", "4h", "90m"); "5h" while an account has none.
export function shortWindowLabel(window: UsageWindow | null): string {
  const minutes = window ? windowMinutes(window) : null;
  if (minutes === null) return "5h";
  const [count, unit] = lengthParts(minutes);
  return `${count}${unit}`;
}

// "5-hour", "4-hour" or "90-minute" for a label that is itself a length under a day; null for any other.
export function shortLengthTitle(label: string): string | null {
  const minutes = labelMinutes(label);
  if (!isShort(minutes)) return null;
  const [count, unit] = lengthParts(minutes);
  return `${count}-${unit === "h" ? "hour" : "minute"}`;
}

export function bucketPeak(bucket: WindowSource): number {
  return Math.max(0, ...bucket.snapshot.windows.map((window) => rateLimitWindowPercent(window) ?? 0));
}

export function orderBucketsWorstFirst(buckets: UsageDashboardBucket[]): UsageDashboardBucket[] {
  return [...buckets].sort((a, b) => bucketPeak(b) - bucketPeak(a));
}

function rawSource(bucket: UsageDashboardBucket, catalog: BackendCatalog | null): string {
  return bucket.origin === "provider"
    ? bucket.provider_label
    : humaniseBackend(bucket.backend, catalog ?? undefined);
}

// The agent or provider shown beside an account's name, or null when it repeats
// the name.
export function accountSource(bucket: UsageDashboardBucket, catalog: BackendCatalog | null): string | null {
  const source = rawSource(bucket, catalog);
  return source === bucket.account_label ? null : source;
}

// "1h 12m", "42m", "3d 4h": how long until a window resets; null once it has, or
// when the time is unknown.
export function formatResetsIn(iso: string | null | undefined, now: number = serverNow()): string | null {
  if (!iso) return null;
  const target = Date.parse(iso);
  if (!Number.isFinite(target) || target <= now) return null;
  const minutes = Math.round((target - now) / 60000);
  if (minutes < 60) return `${Math.max(minutes, 1)}m`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return minutes % 60 ? `${hours}h ${minutes % 60}m` : `${hours}h`;
  const days = Math.floor(hours / 24);
  return hours % 24 ? `${days}d ${hours % 24}h` : `${days}d`;
}

export interface WindowReading {
  kind: UsageWindowKind;
  label: string;
  percent: number;
  tone: UsageTone;
  // "1h 12m", or the backend's own description when it gives no reset time.
  resetsIn: string | null;
}

function readWindow(kind: UsageWindowKind, window: UsageWindow | null, now: number): WindowReading | null {
  const percent = window ? rateLimitWindowPercent(window) : null;
  if (!window || percent === null) return null;
  return {
    kind,
    label: kind === "weekly" ? "WK" : kind === "monthly" ? "MO" : shortWindowLabel(window).toUpperCase(),
    percent,
    tone: usageTone(percent),
    resetsIn: formatResetsIn(window.resets_at, now) ?? window.reset_description ?? null,
  };
}

export function accountWindows(bucket: UsageDashboardBucket, now: number = serverNow()): WindowReading[] {
  return (["short", "weekly", "monthly"] as const)
    .map((kind) => readWindow(kind, findUsageWindow(bucket, kind), now))
    .filter((reading): reading is WindowReading => reading !== null);
}

export interface ConstrainedWindow extends WindowReading {
  accountLabel: string;
  // The agent or provider, or null when it repeats the account's name.
  source: string | null;
}

// The window closest to its limit across every account; the shorter window wins a tie.
export function mostConstrainedWindow(
  buckets: UsageDashboardBucket[],
  now: number = serverNow(),
  catalog: BackendCatalog | null = null,
): ConstrainedWindow | null {
  let best: ConstrainedWindow | null = null;
  for (const bucket of buckets) {
    for (const reading of accountWindows(bucket, now)) {
      const beats =
        best === null ||
        reading.percent > best.percent ||
        (reading.percent === best.percent && WINDOW_ORDER[reading.kind] < WINDOW_ORDER[best.kind]);
      if (beats) {
        best = { ...reading, accountLabel: bucket.account_label, source: accountSource(bucket, catalog) };
      }
    }
  }
  return best;
}

// ─── Provider health ───

export interface ProviderHealthLine {
  text: string;
  danger: boolean;
}

const PROVIDER_ERROR_LABELS: Record<string, ProviderHealthLine> = {
  missing_token: { text: "token missing", danger: true },
  identity_failed: { text: "identity failed", danger: true },
  network: { text: "unreachable", danger: true },
  unknown: { text: "error", danger: true },
  permission_denied: { text: "permission denied", danger: false },
  usage_unavailable: { text: "usage unavailable", danger: false },
};

export function providerHealthLine(status: ProviderUsageStatus): ProviderHealthLine | null {
  const errors = Object.entries(status.error_counts).filter(([, count]) => count > 0);
  if (errors.length === 0) return null;
  // A hard failure (danger) outranks a soft one.
  errors.sort(
    (a, b) =>
      Number(PROVIDER_ERROR_LABELS[b[0]]?.danger ?? true) -
      Number(PROVIDER_ERROR_LABELS[a[0]]?.danger ?? true),
  );
  const entry = PROVIDER_ERROR_LABELS[errors[0][0]] ?? { text: "error", danger: true };
  return { text: `${status.provider_label} · ${entry.text}`, danger: entry.danger };
}

// Health lines for providers that resolved no account bucket but reported an
// error, so a configured provider is visible even with no card.
export function unresolvedProviderHealth(
  buckets: UsageDashboardBucket[],
  providers: ProviderUsageStatus[],
): ProviderHealthLine[] {
  const resolved = new Set(
    buckets.filter((bucket) => bucket.origin === "provider").map((bucket) => bucket.provider_id),
  );
  return providers
    .filter((provider) => !resolved.has(provider.provider_id))
    .map(providerHealthLine)
    .filter((line): line is ProviderHealthLine => line !== null);
}

// The worst account window, escalated by provider errors.
export function overallUsageTone(
  buckets: UsageDashboardBucket[],
  health: ProviderHealthLine[],
): UsageTone {
  let tone: UsageTone = "good";
  for (const bucket of buckets) {
    const bucketTone = rateLimitUsageTone(bucket.snapshot);
    if (bucketTone === "danger") {
      tone = "danger";
      break;
    }
    if (bucketTone === "warn") tone = "warn";
  }
  if (health.some((line) => line.danger)) return "danger";
  if (tone !== "danger" && health.length > 0) return tone === "good" ? "warn" : tone;
  return tone;
}

// ─── Scheduled ───

export interface ScheduledItem {
  key: string;
  kind: "launch" | "message";
  when: number | null;
  whenLabel: string;
  target: string;
  preview: string;
  recurring: boolean;
}

export function formatShortWhen(iso: string | null | undefined, now: number = serverNow()): string {
  if (!iso) return "queued";
  const target = Date.parse(iso);
  if (!Number.isFinite(target)) return "queued";
  const delta = target - now;
  if (delta <= 0) return "due";
  const minutes = Math.round(delta / 60000);
  if (minutes < 60) return `in ${minutes}m`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `in ${hours}h`;
  return `in ${Math.floor(hours / 24)}d`;
}

export interface ScheduledSummary {
  queued: number;
  // Every schedule, finished ones included.
  total: number;
  items: ScheduledItem[];
  overflow: number;
}

export function summarizeScheduled(
  schedules: ScheduledSession[],
  messageSchedules: MessageSchedule[],
  titleById: ReadonlyMap<string, string>,
  limit = 3,
  now: number = serverNow(),
): ScheduledSummary {
  const pendingSessions = schedules.filter((schedule) => schedule.status === "pending");
  const pendingMessages = messageSchedules.filter((message) => message.status === "pending");
  const items: ScheduledItem[] = [
    ...pendingSessions.map((schedule) => ({
      key: `launch:${schedule.id}`,
      kind: "launch" as const,
      when: Date.parse(schedule.scheduled_at),
      whenLabel: formatShortWhen(schedule.scheduled_at, now),
      target: schedule.title?.trim() || `${schedule.backend} session`,
      preview: schedule.initial_prompt?.trim() || schedule.cwd,
      recurring: isRecurring(schedule),
    })),
    ...pendingMessages.map((message) => ({
      key: `message:${message.id}`,
      kind: "message" as const,
      when: isIdle(message) || !message.scheduled_at ? null : Date.parse(message.scheduled_at),
      whenLabel: isIdle(message) ? "when idle" : formatShortWhen(message.scheduled_at, now),
      target: titleById.get(message.session_id)?.trim() || "session",
      preview: message.text?.trim() || "",
      recurring: isRecurring(message),
    })),
  ].sort((a, b) => (a.when ?? Infinity) - (b.when ?? Infinity));
  const queued = items.length;
  const shown = items.slice(0, limit);
  return { queued, total: schedules.length + messageSchedules.length, items: shown, overflow: queued - shown.length };
}

// ─── Board channels ───

export interface ChannelSummary {
  channels: number;
  posts: number;
  lastActivity: string | null;
  // Most recently active first (the API's order).
  top: BoardChannel[];
}

export function summarizeChannels(channels: BoardChannel[], topCount = 3): ChannelSummary {
  const lastActivity =
    channels
      .map((channel) => channel.last_created_at)
      .filter(Boolean)
      .sort()
      .at(-1) ?? null;
  return {
    channels: channels.length,
    posts: channels.reduce((sum, channel) => sum + channel.entry_count, 0),
    lastActivity,
    top: channels.slice(0, topCount),
  };
}
