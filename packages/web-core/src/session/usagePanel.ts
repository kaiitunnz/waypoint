import { humaniseBackend, type BackendCatalog } from "../backends";
import { UNIFIED_TOKEN_LABELS, unifyTokens } from "../tokens";
import { formatCompactNumber } from "../telemetry";
import type { ContextWatchSummary, SessionContextUsage, SessionRecord, SessionTokenUsage } from "../types";
import {
  clampPercent,
  formatRelativeTime,
  formatTokens,
  rateLimitUsageTone,
  rateLimitWindowPercent,
  usageTone,
  type UsageTone,
} from "../usage";
import { formatResetsIn } from "../usageSummary";
import { thresholdMarks, type WatchMark } from "./contextWatch";

// Versioned so a future shape change can coexist with an old saved value.
export const USAGE_POPOVER_SIZE_KEY = "waypoint.usage-popover-size.v1";

// The fill of the window from 0 to 1, or null when it is unknown.
function contextFraction(usage: SessionContextUsage): number | null {
  const windowTokens = usage.context_window_tokens;
  if (!windowTokens || windowTokens <= 0) {
    return null;
  }
  // A snapshot with no used tokens comes from an endpoint that reports only
  // output usage (no prompt/cache accounting), so the fill is unknown rather
  // than genuinely empty: no percentage, not 0%.
  if (usage.used_tokens <= 0) {
    return null;
  }
  return usage.used_tokens / windowTokens;
}

export function sessionCoverageLabel(usage: SessionTokenUsage): string {
  switch (usage.coverage) {
    case "entire_waypoint_session":
      return "Entire Waypoint session";
    case "tracked_since":
      return `Tracked since ${formatRelativeTime(usage.observed_from)}`;
    default:
      return usage.coverage_note ?? "Partial coverage";
  }
}

function breakdownLabel(key: string): string {
  switch (key) {
    case "input_tokens":
      return "Input";
    case "cached_input_tokens":
      return "Cached input";
    case "output_tokens":
      return "Output";
    case "reasoning_output_tokens":
    case "reasoning_tokens":
      return "Reasoning";
    case "cache_read_tokens":
      return "Cache read";
    case "cache_creation_tokens":
    case "cache_write_tokens":
      return "Cache write";
    default:
      return key.replaceAll("_", " ");
  }
}

// One token category: two raw keys can carry the same label.
export interface TokenCount {
  key: string;
  label: string;
  tokens: number;
}

export interface UsagePanelModel {
  sessionId: string | null;
  contextUsage: SessionContextUsage | null;
  tokenUsage: SessionTokenUsage | null;
  rateLimitUsage: SessionRecord["rate_limit_usage"] | null;
  // The context watch on the session, and its thresholds on the context bar.
  contextWatch: ContextWatchSummary | null;
  contextMarks: WatchMark[];
  // Whether there is anything to open a panel for.
  hasUsage: boolean;
  // The clamped context fill, or null when it is unknown.
  contextPercent: number | null;
  contextTone: UsageTone;
  contextWindowTokens: number | null;
  // The endpoint reported a turn but no prompt or cache tokens.
  contextUnreported: boolean;
  // The last turn's nonzero token categories.
  contextBreakdown: TokenCount[];
  rateLimitSourceLabel: string;
  // The more urgent of context pressure and rate-limit pressure.
  tone: UsageTone;
  // Totals over disjoint categories, labelled.
  tokenTotals: TokenCount[];
  hasTokenTotals: boolean;
  // False when nothing is tracked yet and only the coverage line is shown.
  hasTrackedTurns: boolean;
  // The context and rate limits in words, for the control that opens the panel.
  summary: string[];
}

function worse(a: UsageTone, b: UsageTone): UsageTone {
  if (a === "danger" || b === "danger") return "danger";
  if (a === "warn" || b === "warn") return "warn";
  return "good";
}

export function usagePanelModel(session: SessionRecord | null, catalog?: BackendCatalog): UsagePanelModel {
  const contextUsage = session?.context_usage ?? null;
  const tokenUsage = session?.session_token_usage ?? null;
  const rateLimitUsage = session?.rate_limit_usage ?? null;
  const contextWatch = session?.context_watch ?? null;

  const fraction = contextUsage ? contextFraction(contextUsage) : null;
  const percent = fraction === null ? null : Math.round(fraction * 100);
  const contextPercent = clampPercent(percent);
  const contextTone = usageTone(percent);
  const windowTokens = contextUsage?.context_window_tokens ?? 0;
  const contextWindowTokens = windowTokens > 0 ? windowTokens : null;
  const contextUnreported = contextUsage !== null && contextUsage.used_tokens <= 0;

  const contextSummary = contextUsage
    ? contextUnreported
      ? contextWindowTokens !== null
        ? `${formatTokens(contextWindowTokens)} window · usage not reported`
        : "usage not reported"
      : contextWindowTokens !== null && contextPercent !== null
        ? `${formatTokens(contextUsage.used_tokens)} / ${formatTokens(contextWindowTokens)} (${contextPercent}%)`
        : formatTokens(contextUsage.used_tokens)
    : null;

  const rateLimitSummary = rateLimitUsage
    ? rateLimitUsage.windows.length > 0
      ? rateLimitUsage.windows
          .map((entry) => `${entry.label} ${Math.round(entry.used_percent)}%`)
          .join(" · ")
      : rateLimitUsage.notes?.length
        ? rateLimitUsage.notes.join(" · ")
        : null
    : null;

  const rateLimitSourceLabel = rateLimitUsage
    ? rateLimitUsage.origin === "usage_provider"
      ? // Provider projections carry a server-owned display label; flag an
        // unavailable selection so the readout isn't mistaken for live.
        (rateLimitUsage.unavailable
          ? `${rateLimitUsage.source_label ?? "Usage provider"} (unavailable)`
          : rateLimitUsage.source_label) ?? "Usage provider"
      : rateLimitUsage.notes?.length
        ? rateLimitUsage.notes.join(" · ")
        : humaniseBackend(rateLimitUsage.source, catalog)
    : "Unavailable";

  const tokenTotals: TokenCount[] = tokenUsage
    ? Object.entries(unifyTokens(tokenUsage.source, tokenUsage.totals ?? {})).map(([key, tokens]) => ({
        key,
        label: UNIFIED_TOKEN_LABELS[key as keyof typeof UNIFIED_TOKEN_LABELS] ?? key,
        tokens,
      }))
    : [];

  return {
    sessionId: session?.id ?? null,
    contextUsage,
    tokenUsage,
    rateLimitUsage,
    contextWatch,
    contextMarks: contextWatch ? thresholdMarks(contextWatch, fraction) : [],
    hasUsage: contextUsage !== null || tokenUsage !== null || rateLimitUsage !== null,
    contextPercent,
    contextTone,
    contextWindowTokens,
    contextUnreported,
    contextBreakdown: contextUsage
      ? Object.entries(contextUsage.breakdown ?? {})
          .filter(([, tokens]) => tokens > 0)
          .map(([key, tokens]) => ({ key, label: breakdownLabel(key), tokens }))
      : [],
    rateLimitSourceLabel,
    tone: worse(contextTone, rateLimitUsageTone(rateLimitUsage)),
    tokenTotals,
    hasTokenTotals: tokenUsage !== null && Object.keys(tokenUsage.totals ?? {}).length > 0,
    hasTrackedTurns: tokenUsage !== null && tokenUsage.tracked_turns > 0,
    summary: [
      contextSummary ? `Current context ${contextSummary}` : null,
      rateLimitSummary ? `Rate limits ${rateLimitSummary}` : null,
    ].filter((part) => part !== null),
  };
}

// One bar: the context window, or a rate-limit window.
export interface UsageBar {
  id: string;
  kind: "context" | "window";
  label: string;
  // Null where the fill is unknown.
  percent: number | null;
  tone: UsageTone;
  // "620K of 1M", "resets in 1h 12m".
  detail: string | null;
}

export function usageBars(model: UsagePanelModel, now: number): UsageBar[] {
  const bars: UsageBar[] = [];
  for (const window of model.rateLimitUsage?.windows ?? []) {
    const percent = rateLimitWindowPercent(window);
    const resets = formatResetsIn(window.resets_at, now);
    bars.push({
      id: `window-${window.id}`,
      kind: "window",
      label: window.label,
      percent,
      tone: usageTone(percent),
      detail: resets ? `resets in ${resets}` : (window.reset_description ?? null),
    });
  }
  const { contextUsage, contextWindowTokens } = model;
  if (contextUsage) {
    const used = formatCompactNumber(contextUsage.used_tokens);
    const window = contextWindowTokens !== null ? formatCompactNumber(contextWindowTokens) : null;
    bars.push({
      id: "context",
      kind: "context",
      label: "Context",
      percent: model.contextPercent,
      tone: model.contextTone,
      detail: model.contextUnreported
        ? window
          ? `${window} window, usage not reported`
          : "usage not reported"
        : window
          ? `${used} of ${window}`
          : used,
    });
  }
  return bars;
}
