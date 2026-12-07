import { humaniseBackend, type BackendCatalog } from "./backends";
import { serverNow } from "./serverClock";
import { byRecency } from "./sessionHistory";
import { formatCompactNumber } from "./telemetry";
import type {
  ProviderErrorState,
  ProviderUsageMetadata,
  ProviderUsageStatus,
  SessionRecord,
  UsageDashboardBucket,
  UsageDashboardResponse,
  UsageWindow,
} from "./types";
import { rateLimitWindowPercent, usageTone, type UsageTone } from "./usage";
import { formatResetsIn } from "./usageSummary";

// The Usage page's rules: what each account card lists, in what order, and how a problem or a
// reading that predates its reset is told.

// Sessions an account card shows before "Show all N".
export const SESSION_FOLD = 4;

const SECOND = 1000;
const MINUTE = 60 * SECOND;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

const finite = (value: number | null | undefined): value is number =>
  typeof value === "number" && Number.isFinite(value);

const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? "" : "s"}`;

// "just now", "5 minutes ago", "2 days ago", "5 months ago"; null when the time is unknown.
export function formatAgo(iso: string | null | undefined, now: number = serverNow()): string | null {
  if (!iso) return null;
  const at = Date.parse(iso);
  if (!Number.isFinite(at)) return null;
  const elapsed = Math.max(0, now - at);
  if (elapsed < 45 * SECOND) return "just now";
  const minutes = Math.max(1, Math.floor(elapsed / MINUTE));
  if (minutes < 60) return `${plural(minutes, "minute")} ago`;
  const hours = Math.floor(elapsed / HOUR);
  if (hours < 24) return `${plural(hours, "hour")} ago`;
  const days = Math.floor(elapsed / DAY);
  if (days < 60) return `${plural(days, "day")} ago`;
  const months = Math.floor(days / 30);
  if (months < 12) return `${plural(months, "month")} ago`;
  return `${plural(Math.max(1, Math.floor(days / 365)), "year")} ago`;
}

// ─── Windows ───

export interface UsageWindowView {
  id: string;
  // "5-hour" and "Weekly" for the two kinds every agent reports; any other window keeps its own label.
  title: string;
  // Null when the API gives none: an empty track and a dash.
  percent: number | null;
  // "good" for a window whose reading predates its reset, which applies no pressure.
  tone: UsageTone;
  // "Resets in 1h 12m", "Reset 5 months ago", or the agent's own description.
  reset: string | null;
  // resets_at has passed: the percent is from before the reset.
  past: boolean;
  // "4.2M of 45M tokens · 40.8M left" where the API gives tokens.
  tokens: string | null;
}

const FIVE_HOUR_LABELS = new Set(["5h", "5 h", "5 hour", "5 hours", "5-hour", "5-hours", "five hour", "five-hour", "five_hour"]);
const WEEKLY_LABELS = new Set(["weekly", "week", "7d", "7 d", "7 day", "7 days", "7-day", "seven day", "seven-day", "seven_day"]);

// Exact aliases only: "Weekly Opus" is its own window and keeps its label.
function windowTitle(window: UsageWindow): string {
  const label = (window.label ?? "").trim();
  const key = label.toLowerCase();
  if (FIVE_HOUR_LABELS.has(key)) return "5-hour";
  if (WEEKLY_LABELS.has(key)) return "Weekly";
  if (label) return label;
  const id = (window.id ?? "").replace(/[_-]+/g, " ").trim();
  return id ? id.charAt(0).toUpperCase() + id.slice(1) : "Window";
}

function windowReset(window: UsageWindow, now: number): { text: string | null; past: boolean } {
  const at = window.resets_at ? Date.parse(window.resets_at) : Number.NaN;
  if (Number.isFinite(at)) {
    if (at > now) {
      const left = formatResetsIn(window.resets_at, now);
      return { text: left ? `Resets in ${left}` : null, past: false };
    }
    const ago = formatAgo(window.resets_at, now);
    return { text: ago ? `Reset ${ago}` : null, past: true };
  }
  return { text: window.reset_description?.trim() || null, past: false };
}

function windowTokens(window: UsageWindow): string | null {
  const used = finite(window.used_tokens) ? window.used_tokens : null;
  const limit = finite(window.limit_tokens) ? window.limit_tokens : null;
  const left = finite(window.remaining_tokens) ? window.remaining_tokens : null;
  const main =
    used !== null && limit !== null
      ? `${formatCompactNumber(used)} of ${formatCompactNumber(limit)} tokens`
      : used !== null
        ? `${formatCompactNumber(used)} tokens used`
        : limit !== null
          ? `${formatCompactNumber(limit)} token limit`
          : null;
  const rest = left !== null ? `${formatCompactNumber(left)} left` : null;
  return [main, rest].filter((part): part is string => part !== null).join(" · ") || null;
}

// Every window the API returns, shortest first; a window with no length keeps its place after those with one.
export function usageWindowViews(windows: UsageWindow[], now: number = serverNow()): UsageWindowView[] {
  return windows
    .map((window, index) => ({ window, index }))
    .sort((a, b) => {
      const left = finite(a.window.window_minutes) ? a.window.window_minutes : Infinity;
      const right = finite(b.window.window_minutes) ? b.window.window_minutes : Infinity;
      if (left === right) return a.index - b.index;
      return left < right ? -1 : 1;
    })
    .map(({ window }) => {
      const percent = rateLimitWindowPercent(window);
      const reset = windowReset(window, now);
      return {
        id: window.id,
        title: windowTitle(window),
        percent,
        tone: reset.past ? "good" : usageTone(percent),
        reset: reset.text,
        past: reset.past,
        tokens: windowTokens(window),
      };
    });
}

// ─── Provider problems ───

export interface ProviderProblem {
  text: string;
  // Hard: nothing works until the human acts. Soft: the provider answers but gives no usage.
  severity: "hard" | "soft";
  // "Last worked 3 days ago" or "Never worked".
  when: string;
}

// In the order the worst is picked; a new ProviderErrorState fails the type check until it is here.
const PROBLEMS: Record<ProviderErrorState, { text: string; severity: ProviderProblem["severity"] }> = {
  missing_token: { text: "Token missing", severity: "hard" },
  identity_failed: { text: "Token not accepted", severity: "hard" },
  network: { text: "Unreachable", severity: "hard" },
  unknown: { text: "Error", severity: "hard" },
  permission_denied: { text: "Permission denied", severity: "soft" },
  usage_unavailable: { text: "Usage unavailable", severity: "soft" },
  no_matching_usage: { text: "No matching usage", severity: "soft" },
};

// The later of two times, or null when neither parses.
function latestTime(...times: (string | null | undefined)[]): string | null {
  let best: string | null = null;
  let bestMs = -Infinity;
  for (const time of times) {
    const ms = time ? Date.parse(time) : Number.NaN;
    if (time && Number.isFinite(ms) && ms > bestMs) {
      best = time;
      bestMs = ms;
    }
  }
  return best;
}

// One problem per provider, the worst its refresh reported; null when it is off or has none. The status's
// last success is forgotten on a restart while the accounts' snapshots are kept, so an account's own
// `lastWorked` counts too.
export function providerProblem(
  status: ProviderUsageStatus,
  now: number = serverNow(),
  lastWorked?: string | null,
): ProviderProblem | null {
  if (!status.enabled) return null;
  const present = new Set(
    Object.entries(status.error_counts ?? {})
      .filter(([, count]) => count > 0)
      .map(([state]) => state),
  );
  if (present.size === 0) return null;
  const worst = (Object.keys(PROBLEMS) as ProviderErrorState[]).find((state) => present.has(state));
  const ago = formatAgo(latestTime(status.last_success_at, lastWorked), now);
  return {
    text: worst ? PROBLEMS[worst].text : "Error",
    severity: worst ? PROBLEMS[worst].severity : "hard",
    when: ago ? `Last worked ${ago}` : "Never worked",
  };
}

// ─── Provider details ───

export interface ProviderDetailsView {
  stats: { key: "requests" | "cost" | "last"; value: string; label: string }[];
  models: { model: string; tokens: string | null; cost: string | null }[];
}

const COUNT_FORMATTER = new Intl.NumberFormat("en-US");
const COST_FORMATTER = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });

function formatCost(value: number): string {
  return value > 0 && value < 0.01 ? "<$0.01" : COST_FORMATTER.format(value);
}

// Only what the API gives; null when it gives nothing.
export function providerDetails(
  metadata: ProviderUsageMetadata | null | undefined,
  now: number = serverNow(),
): ProviderDetailsView | null {
  if (!metadata) return null;
  const stats: ProviderDetailsView["stats"] = [];
  if (finite(metadata.requests_7d) && metadata.requests_7d >= 0) {
    stats.push({
      key: "requests",
      value: COUNT_FORMATTER.format(metadata.requests_7d),
      label: metadata.requests_7d === 1 ? "request" : "requests",
    });
  }
  if (finite(metadata.total_cost_7d)) {
    stats.push({ key: "cost", value: formatCost(metadata.total_cost_7d), label: "cost" });
  }
  const last = formatAgo(metadata.last_ts, now);
  if (last) stats.push({ key: "last", value: last, label: "last request" });

  const models = (metadata.model_breakdown ?? [])
    .filter((entry) => typeof entry.model === "string" && entry.model !== "")
    .map((entry, index) => ({
      index,
      model: entry.model,
      tokens: finite(entry.tokens) ? entry.tokens : null,
      cost: finite(entry.cost) ? entry.cost : null,
    }))
    .sort(
      (a, b) =>
        (b.cost ?? -Infinity) - (a.cost ?? -Infinity) ||
        (b.tokens ?? -Infinity) - (a.tokens ?? -Infinity) ||
        a.index - b.index,
    )
    .map((entry) => ({
      model: entry.model,
      tokens: entry.tokens === null ? null : formatCompactNumber(entry.tokens),
      cost: entry.cost === null ? null : formatCost(entry.cost),
    }));

  return stats.length > 0 || models.length > 0 ? { stats, models } : null;
}

// ─── Accounts ───

// How an account finds its sessions: a session bucket lists them; a provider bucket's `session_ids` is always
// empty, so they are the sessions that read that provider account.
export type AccountSessionRef =
  | { kind: "ids"; ids: string[] }
  | { kind: "provider"; providerId: string; accountKey: string };

export interface AccountView {
  key: string;
  name: string;
  // The agent or provider; null when it would repeat the name.
  source: string | null;
  // "Updated 3 minutes ago"; warn when the reading is stale, unavailable or wholly past its resets.
  updated: { text: string | null; warn: boolean };
  windows: UsageWindowView[];
  // At least one window with a percent that has not passed its reset.
  live: boolean;
  sessionRef: AccountSessionRef | null;
  problem: ProviderProblem | null;
  details: ProviderDetailsView | null;
}

function updatedLine(
  updatedAt: string | null | undefined,
  prefix: string | null,
  warn: boolean,
  now: number,
): AccountView["updated"] {
  const ago = formatAgo(updatedAt, now);
  const tail = ago ? `updated ${ago}` : null;
  const text = prefix ? (tail ? `${prefix} · ${tail}` : prefix) : tail ? `Updated ${ago}` : null;
  return { text, warn };
}

function providerProblemOf(
  status: ProviderUsageStatus | undefined,
  now: number,
  lastWorked?: string | null,
): ProviderProblem | null {
  return status ? providerProblem(status, now, lastWorked) : null;
}

function bucketAccount(
  bucket: UsageDashboardBucket,
  catalog: BackendCatalog | null,
  statuses: Map<string, ProviderUsageStatus>,
  now: number,
): AccountView {
  const windows = usageWindowViews(bucket.snapshot.windows, now);
  const live = windows.some((window) => window.percent !== null && !window.past);
  const wholly = windows.length > 0 && windows.every((window) => window.past);
  if (bucket.origin === "provider") {
    const stale = bucket.health.stale;
    return {
      key: `provider:${bucket.provider_id}:${bucket.account_key}`,
      name: bucket.account_label,
      source: bucket.provider_label === bucket.account_label ? null : bucket.provider_label,
      updated: updatedLine(bucket.snapshot.updated_at, stale ? "Stale" : null, stale || wholly, now),
      windows,
      live,
      sessionRef: { kind: "provider", providerId: bucket.provider_id, accountKey: bucket.account_key },
      problem: providerProblemOf(statuses.get(bucket.provider_id), now, bucket.health.last_success_at),
      details: providerDetails(bucket.metadata, now),
    };
  }
  const source = humaniseBackend(bucket.backend, catalog ?? undefined);
  const snapshot = bucket.snapshot;
  const flag = snapshot.unavailable ? "Unavailable" : snapshot.stale ? "Stale" : null;
  return {
    key: `session:${bucket.backend}:${bucket.account_key}`,
    name: bucket.account_label,
    source: source === bucket.account_label ? null : source,
    updated: updatedLine(snapshot.updated_at, flag, flag !== null || wholly, now),
    windows,
    live,
    sessionRef: { kind: "ids", ids: bucket.session_ids },
    problem: null,
    details: null,
  };
}

function peak(account: AccountView): number {
  return Math.max(
    -1,
    ...account.windows.filter((window) => !window.past).map((window) => window.percent ?? -1),
  );
}

// The cards, worst live window first (the order the home reads), then accounts with nothing live, then a card
// for every provider that has a problem and no account.
export function buildAccounts(
  response: UsageDashboardResponse,
  catalog: BackendCatalog | null,
  now: number = serverNow(),
): AccountView[] {
  const statuses = new Map(response.providers.map((status) => [status.provider_id, status]));
  const cards = response.buckets
    .map((bucket) => bucketAccount(bucket, catalog, statuses, now))
    .map((account) => ({ account, peak: peak(account) }))
    .sort((a, b) => Number(b.account.live) - Number(a.account.live) || b.peak - a.peak)
    .map(({ account }) => account);
  const carded = new Set(
    response.buckets.flatMap((bucket) => (bucket.origin === "provider" ? [bucket.provider_id] : [])),
  );
  const alone = response.providers
    .filter((status) => !carded.has(status.provider_id))
    .flatMap((status): AccountView[] => {
      const problem = providerProblem(status, now);
      if (!problem) return [];
      return [
        {
          key: `provider:${status.provider_id}`,
          name: status.provider_label,
          source: null,
          updated: { text: null, warn: false },
          windows: [],
          live: false,
          sessionRef: null,
          problem,
          details: null,
        },
      ];
    });
  return [...cards, ...alone];
}

// The account's sessions that have not exited, newest first. `sessions` is the list the home shows, so the
// assistant's and telemetry's sessions are never in it; one the list does not carry is skipped.
export function accountSessions(account: Pick<AccountView, "sessionRef">, sessions: SessionRecord[]): SessionRecord[] {
  const ref = account.sessionRef;
  if (!ref) return [];
  const wanted = ref.kind === "ids" ? new Set(ref.ids) : null;
  return sessions
    .filter((session) => {
      if (session.status === "exited") return false;
      if (wanted) return wanted.has(session.id);
      return (
        ref.kind === "provider" &&
        session.usage_limit_source === "usage_provider" &&
        session.usage_provider_id === ref.providerId &&
        session.usage_provider_account_key === ref.accountKey
      );
    })
    .sort(byRecency);
}

export interface FoldedSessions {
  shown: SessionRecord[];
  // More than SESSION_FOLD: the card offers "Show all N" and "Show less".
  foldable: boolean;
}

export function foldedSessions(sessions: SessionRecord[], expanded: boolean): FoldedSessions {
  const foldable = sessions.length > SESSION_FOLD;
  return { shown: foldable && !expanded ? sessions.slice(0, SESSION_FOLD) : sessions, foldable };
}
