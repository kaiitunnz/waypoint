import { describe, expect, it } from "vitest";

import type {
  ProviderUsageDashboardBucket,
  ProviderUsageStatus,
  SessionRecord,
  SessionUsageDashboardBucket,
  UsageDashboardResponse,
  UsageWindow,
} from "./types";
import {
  SESSION_FOLD,
  accountSessions,
  buildAccounts,
  foldedSessions,
  formatAgo,
  providerDetails,
  providerProblem,
  usageWindowViews,
} from "./usagePage";

const NOW = Date.parse("2026-12-07T12:00:00Z");
const ago = (ms: number) => new Date(NOW - ms).toISOString();
const ahead = (ms: number) => new Date(NOW + ms).toISOString();
const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

const win = (overrides: Partial<UsageWindow>): UsageWindow => ({
  id: "w",
  label: "5h",
  used_percent: 10,
  ...overrides,
});

function sessionBucket(
  label: string,
  windows: UsageWindow[],
  extra: Record<string, unknown> = {},
): SessionUsageDashboardBucket {
  const { snapshot, ...rest } = extra;
  return {
    origin: "session",
    backend: "claude_code",
    account_key: label,
    account_label: label,
    snapshot: { source: "claude_code", updated_at: ago(3 * MINUTE), windows, ...(snapshot as object) },
    session_ids: [],
    ...rest,
  } as unknown as SessionUsageDashboardBucket;
}

function providerBucket(
  windows: UsageWindow[],
  extra: Record<string, unknown> = {},
): ProviderUsageDashboardBucket {
  return {
    origin: "provider",
    provider_id: "lumid",
    provider_type: "lumid",
    provider_label: "Lumid",
    account_key: "acct",
    account_label: "ada@example.edu",
    snapshot: { source_id: "lumid", updated_at: ago(2 * MINUTE), windows },
    metadata: {},
    health: { stale: false, last_success_at: ago(2 * MINUTE) },
    session_ids: [],
    ...extra,
  } as unknown as ProviderUsageDashboardBucket;
}

const status = (overrides: Partial<ProviderUsageStatus> = {}): ProviderUsageStatus => ({
  provider_id: "lumid",
  provider_type: "lumid",
  provider_label: "Lumid",
  enabled: true,
  stale: false,
  last_attempt_at: ago(MINUTE),
  last_success_at: ago(3 * DAY),
  result_counts: {},
  error_counts: {},
  ...overrides,
});

const response = (
  buckets: UsageDashboardResponse["buckets"],
  providers: ProviderUsageStatus[] = [],
): UsageDashboardResponse => ({ buckets, providers });

function session(id: string, overrides: Partial<SessionRecord> = {}): SessionRecord {
  return {
    id,
    status: "idle",
    last_event_at: "2026-12-07T10:00:00Z",
    usage_limit_source: "plugin",
    ...overrides,
  } as unknown as SessionRecord;
}

describe("formatAgo", () => {
  it("climbs from just now to years in long form", () => {
    expect(formatAgo(ago(10_000), NOW)).toBe("just now");
    expect(formatAgo(ago(50_000), NOW)).toBe("1 minute ago");
    expect(formatAgo(ago(59 * MINUTE + 59_000), NOW)).toBe("59 minutes ago");
    expect(formatAgo(ago(HOUR), NOW)).toBe("1 hour ago");
    expect(formatAgo(ago(23 * HOUR + 59 * MINUTE), NOW)).toBe("23 hours ago");
    expect(formatAgo(ago(DAY), NOW)).toBe("1 day ago");
    expect(formatAgo(ago(59 * DAY), NOW)).toBe("59 days ago");
    expect(formatAgo(ago(150 * DAY), NOW)).toBe("5 months ago");
    expect(formatAgo(ago(360 * DAY), NOW)).toBe("1 year ago");
    expect(formatAgo(ago(800 * DAY), NOW)).toBe("2 years ago");
  });

  it("reads a time ahead of now as just now and an unknown one as null", () => {
    expect(formatAgo(ahead(5 * MINUTE), NOW)).toBe("just now");
    expect(formatAgo(null, NOW)).toBeNull();
    expect(formatAgo("not a time", NOW)).toBeNull();
  });
});

describe("usageWindowViews", () => {
  it("titles a label that is a length by it, the weekly aliases as Weekly, and keeps every other label", () => {
    const views = usageWindowViews(
      [
        win({ id: "a", label: "5h" }),
        win({ id: "b", label: "Weekly" }),
        win({ id: "c", label: "7d" }),
        win({ id: "d", label: "Weekly Opus" }),
        win({ id: "e", label: "5H" }),
        win({ id: "f", label: "4h" }),
        win({ id: "g", label: "4h Opus", scope: "Opus" }),
        win({ id: "h", label: "3h" }),
        win({ id: "i", label: "6h" }),
        win({ id: "j", label: "90m" }),
        win({ id: "k", label: "1h" }),
        win({ id: "l", label: "Primary Window", window_minutes: 300 }),
        win({ id: "m", label: "24h" }),
        win({ id: "n", label: "Opus", scope: "Opus", window_minutes: 10080 }),
        win({ id: "o", label: "Code review 5h", scope: "Code review", window_minutes: 300 }),
        win({ id: "p", label: "0h" }),
      ],
      NOW,
    );
    expect(Object.fromEntries(views.map((view) => [view.id, view.title]))).toEqual({
      a: "5-hour",
      b: "Weekly",
      c: "Weekly",
      d: "Weekly Opus",
      e: "5-hour",
      f: "4-hour",
      g: "4h Opus",
      h: "3-hour",
      i: "6-hour",
      j: "90-minute",
      k: "1-hour",
      l: "Primary Window",
      m: "24h",
      n: "Opus",
      o: "Code review 5h",
      p: "0h",
    });
  });

  it("falls back to the id for an empty label and to Window for neither", () => {
    const views = usageWindowViews([win({ id: "seven_day_opus", label: "  " }), win({ id: "", label: "" })], NOW);
    expect(views.map((view) => view.title)).toEqual(["Seven day opus", "Window"]);
  });

  it("orders by window length, windows with no length after those with one, ties in API order", () => {
    const views = usageWindowViews(
      [
        win({ id: "none-1", label: "A" }),
        win({ id: "week", label: "B", window_minutes: 10080 }),
        win({ id: "none-2", label: "C" }),
        win({ id: "hours", label: "D", window_minutes: 300 }),
        win({ id: "week-2", label: "E", window_minutes: 10080 }),
      ],
      NOW,
    );
    expect(views.map((view) => view.id)).toEqual(["hours", "week", "week-2", "none-1", "none-2"]);
  });

  it("tells a reset to come, one that passed, one the agent only describes, and none", () => {
    const [soon, past, described, none] = usageWindowViews(
      [
        win({ id: "1", window_minutes: 1, resets_at: ahead(HOUR + 12 * MINUTE) }),
        win({ id: "2", window_minutes: 2, resets_at: ago(150 * DAY) }),
        win({ id: "3", window_minutes: 3, reset_description: " Resets Mon " }),
        win({ id: "4", window_minutes: 4 }),
      ],
      NOW,
    );
    expect([soon.reset, soon.past]).toEqual(["Resets in 1h 12m", false]);
    expect([past.reset, past.past]).toEqual(["Reset 5 months ago", true]);
    expect([described.reset, described.past]).toEqual(["Resets Mon", false]);
    expect([none.reset, none.past]).toEqual([null, false]);
  });

  it("applies pressure by percent, and none to a reading that predates its reset", () => {
    const [calm, warn, danger, past, unknown] = usageWindowViews(
      [
        win({ id: "1", window_minutes: 1, used_percent: 41 }),
        win({ id: "2", window_minutes: 2, used_percent: 77 }),
        win({ id: "3", window_minutes: 3, used_percent: 92.4 }),
        win({ id: "4", window_minutes: 4, used_percent: 92, resets_at: ago(DAY) }),
        win({ id: "5", window_minutes: 5, used_percent: -1 }),
      ],
      NOW,
    );
    expect([calm.percent, calm.tone]).toEqual([41, "good"]);
    expect([warn.percent, warn.tone]).toEqual([77, "warn"]);
    expect([danger.percent, danger.tone]).toEqual([92, "danger"]);
    expect([past.percent, past.tone, past.past]).toEqual([92, "good", true]);
    expect([unknown.percent, unknown.tone]).toEqual([null, "good"]);
  });

  it("words the tokens a window gives", () => {
    const text = (overrides: Partial<UsageWindow>) => usageWindowViews([win(overrides)], NOW)[0].tokens;
    expect(text({ used_tokens: 4_200_000, limit_tokens: 45_000_000, remaining_tokens: 40_800_000 })).toBe(
      "4.2M of 45M tokens · 40.8M left",
    );
    expect(text({ used_tokens: 4_200_000, limit_tokens: 45_000_000 })).toBe("4.2M of 45M tokens");
    expect(text({ used_tokens: 4_200_000 })).toBe("4.2M tokens used");
    expect(text({ limit_tokens: 45_000_000 })).toBe("45M token limit");
    expect(text({ remaining_tokens: 81_000_000 })).toBe("81M left");
    expect(text({ used_tokens: null, limit_tokens: null, remaining_tokens: null })).toBeNull();
    expect(text({})).toBeNull();
  });
});

describe("providerProblem", () => {
  it("names each state and whether it is hard", () => {
    const of = (state: string) => providerProblem(status({ error_counts: { [state]: 1 } }), NOW);
    expect(of("missing_token")).toMatchObject({ text: "Token missing", severity: "hard" });
    expect(of("identity_failed")).toMatchObject({ text: "Token not accepted", severity: "hard" });
    expect(of("network")).toMatchObject({ text: "Unreachable", severity: "hard" });
    expect(of("unknown")).toMatchObject({ text: "Error", severity: "hard" });
    expect(of("permission_denied")).toMatchObject({ text: "Permission denied", severity: "soft" });
    expect(of("usage_unavailable")).toMatchObject({ text: "Usage unavailable", severity: "soft" });
  });

  it("picks the worst when several are reported and reads a key it does not know as an error", () => {
    const mixed = providerProblem(
      status({ error_counts: { usage_unavailable: 2, permission_denied: 1, identity_failed: 1 } }),
      NOW,
    );
    expect(mixed).toMatchObject({ text: "Token not accepted", severity: "hard" });
    expect(providerProblem(status({ error_counts: { brand_new: 1 } }), NOW)).toMatchObject({
      text: "Error",
      severity: "hard",
    });
  });

  it("dates a problem by the account's own last success, else the status's, else says it never worked", () => {
    const failing = status({ error_counts: { network: 1 }, last_success_at: ago(HOUR) });
    expect(providerProblem(failing, NOW, ago(3 * DAY))?.when).toBe("Last worked 3 days ago");
    expect(providerProblem(failing, NOW, null)?.when).toBe("Last worked 1 hour ago");
    expect(providerProblem(failing, NOW)?.when).toBe("Last worked 1 hour ago");
    const forgot = status({ error_counts: { network: 1 }, last_success_at: null });
    expect(providerProblem(forgot, NOW, ago(3 * DAY))?.when).toBe("Last worked 3 days ago");
    expect(providerProblem(forgot, NOW, null)?.when).toBe("Never worked");
  });

  it("has none for a provider that is off, has no errors, or counts zero", () => {
    expect(providerProblem(status({ enabled: false, error_counts: { network: 1 } }), NOW)).toBeNull();
    expect(providerProblem(status(), NOW)).toBeNull();
    expect(providerProblem(status({ error_counts: { network: 0 } }), NOW)).toBeNull();
  });
});

describe("providerDetails", () => {
  it("renders only the fields the API gives", () => {
    expect(providerDetails({ requests_7d: 18491, last_ts: ago(2 * MINUTE) }, NOW)).toEqual({
      stats: [
        { key: "requests", value: "18,491", label: "requests" },
        { key: "last", value: "2 minutes ago", label: "last request" },
      ],
      models: [],
    });
    expect(providerDetails({ total_cost_7d: 214.6 }, NOW)?.stats).toEqual([
      { key: "cost", value: "$214.60", label: "cost" },
    ]);
  });

  it("is null when nothing is given, null fields and NaN included", () => {
    expect(providerDetails({}, NOW)).toBeNull();
    expect(
      providerDetails(
        { requests_7d: null, total_cost_7d: Number.NaN, last_ts: "nope", model_breakdown: [] },
        NOW,
      ),
    ).toBeNull();
  });

  it("counts one request in the singular and a tiny cost as under a cent", () => {
    expect(providerDetails({ requests_7d: 1 }, NOW)?.stats[0]).toMatchObject({ value: "1", label: "request" });
    expect(providerDetails({ total_cost_7d: 0.004 }, NOW)?.stats[0].value).toBe("<$0.01");
    expect(providerDetails({ total_cost_7d: 0 }, NOW)?.stats[0].value).toBe("$0.00");
  });

  it("lists models by cost then tokens, keeping a model with a missing figure", () => {
    const details = providerDetails(
      {
        model_breakdown: [
          { model: "haiku", tokens: 19_000_000, cost: 4.5 },
          { model: "opus", tokens: 302_000_000, cost: 171.2 },
          { model: "no-cost-big", tokens: 900_000_000, cost: null },
          { model: "no-cost-small", tokens: 1_000, cost: null },
          { model: "", tokens: 5, cost: 1 },
          { model: "bare" },
        ],
      },
      NOW,
    );
    expect(details?.models).toEqual([
      { model: "opus", tokens: "302M", cost: "$171.20" },
      { model: "haiku", tokens: "19M", cost: "$4.50" },
      { model: "no-cost-big", tokens: "900M", cost: null },
      { model: "no-cost-small", tokens: "1K", cost: null },
      { model: "bare", tokens: null, cost: null },
    ]);
    expect(details?.stats).toEqual([]);
  });
});

describe("buildAccounts", () => {
  it("orders by the worst live window, accounts with nothing live after, ties in API order", () => {
    const accounts = buildAccounts(
      response([
        sessionBucket("calm", [win({ used_percent: 34 })]),
        sessionBucket("old", [win({ used_percent: 92, resets_at: ago(150 * DAY) })]),
        sessionBucket("hot", [win({ used_percent: 92 })]),
        sessionBucket("empty", []),
        sessionBucket("tie-a", [win({ used_percent: 50 })]),
        sessionBucket("zero", [win({ used_percent: 0 })]),
        sessionBucket("tie-b", [win({ used_percent: 50 })]),
        sessionBucket("unknown", [win({ used_percent: -1 })]),
      ]),
      null,
      NOW,
    );
    expect(accounts.map((account) => account.name)).toEqual([
      "hot",
      "tie-a",
      "tie-b",
      "calm",
      "zero",
      "old",
      "empty",
      "unknown",
    ]);
  });

  it("ranks an account by its live windows only, not by one past its reset", () => {
    const accounts = buildAccounts(
      response([
        sessionBucket("half", [win({ used_percent: 50 })]),
        sessionBucket("mixed", [
          win({ id: "5h", window_minutes: 300, used_percent: 92, resets_at: ago(HOUR) }),
          win({ id: "week", window_minutes: 10080, used_percent: 20 }),
        ]),
      ]),
      null,
      NOW,
    );
    expect(accounts.map((account) => account.name)).toEqual(["half", "mixed"]);
  });

  it("names the source and drops it when it only repeats the name", () => {
    const [named, repeated] = buildAccounts(
      response([
        sessionBucket("ada@example.edu", [win({ used_percent: 2 })]),
        sessionBucket("Claude Code", [win({ used_percent: 1 })]),
      ]),
      null,
      NOW,
    );
    expect(named.source).toBe("Claude Code");
    expect(repeated.source).toBeNull();
  });

  it("words the updated line, warning when stale, unavailable or wholly past its resets", () => {
    const line = (extra: Record<string, unknown>, windows = [win({ used_percent: 5 })]) =>
      buildAccounts(response([sessionBucket("a", windows, extra)]), null, NOW)[0].updated;
    expect(line({})).toEqual({ text: "Updated 3 minutes ago", warn: false });
    expect(line({ snapshot: { stale: true } })).toEqual({ text: "Stale · updated 3 minutes ago", warn: true });
    expect(line({ snapshot: { unavailable: true } })).toEqual({
      text: "Unavailable · updated 3 minutes ago",
      warn: true,
    });
    expect(line({ snapshot: { updated_at: ago(150 * DAY) } }, [win({ resets_at: ago(150 * DAY) })])).toEqual({
      text: "Updated 5 months ago",
      warn: true,
    });
    expect(line({ snapshot: { updated_at: "bad", stale: true } })).toEqual({ text: "Stale", warn: true });
    expect(line({ snapshot: { updated_at: "bad" } })).toEqual({ text: null, warn: false });
  });

  it("builds a provider card with its details and its provider's problem", () => {
    const [card] = buildAccounts(
      response(
        [
          providerBucket([win({ used_percent: 84 })], {
            metadata: { requests_7d: 12840 },
            health: { stale: true, last_success_at: ago(2 * DAY) },
          }),
        ],
        [status({ error_counts: { permission_denied: 1 } })],
      ),
      null,
      NOW,
    );
    expect(card.name).toBe("ada@example.edu");
    expect(card.source).toBe("Lumid");
    expect(card.updated).toEqual({ text: "Stale · updated 2 minutes ago", warn: true });
    expect(card.problem).toMatchObject({ text: "Permission denied", severity: "soft" });
    expect(card.details?.stats[0]).toMatchObject({ key: "requests", value: "12,840" });
    expect(card.sessionRef).toEqual({
      kind: "provider",
      selection: { source: "usage_provider", providerId: "lumid", accountKey: "acct" },
    });
  });

  it("dates each failing card's problem by its own account's last success, not the provider's", () => {
    const accounts = buildAccounts(
      response(
        [
          providerBucket([win({})], { health: { stale: true, last_success_at: ago(2 * HOUR) } }),
          providerBucket([win({})], {
            account_key: "two",
            account_label: "two@example.edu",
            health: { stale: true, last_success_at: ago(3 * DAY) },
          }),
        ],
        [status({ error_counts: { permission_denied: 1 }, last_success_at: ago(DAY) })],
      ),
      null,
      NOW,
    );
    expect(accounts.map((account) => account.problem?.when)).toEqual(["Last worked 2 hours ago", "Last worked 3 days ago"]);
  });

  it("puts a provider's problem on the card whose account failed the latest attempt, not on one that worked", () => {
    const attempt = ago(MINUTE);
    const accounts = buildAccounts(
      response(
        [
          providerBucket([win({})], { health: { stale: false, last_success_at: attempt } }),
          providerBucket([win({})], {
            account_key: "two",
            account_label: "two@example.edu",
            health: { stale: true, last_success_at: ago(3 * DAY) },
          }),
        ],
        [status({ error_counts: { network: 1 }, last_attempt_at: attempt })],
      ),
      null,
      NOW,
    );
    expect(accounts.map((account) => account.problem?.text ?? null)).toEqual([null, "Unreachable"]);
  });

  it("gives a problem that no account card carries its own card after the cards", () => {
    const attempt = ago(MINUTE);
    const accounts = buildAccounts(
      response(
        [providerBucket([win({})], { health: { stale: false, last_success_at: attempt } })],
        [status({ error_counts: { identity_failed: 1 }, last_attempt_at: attempt, last_success_at: attempt })],
      ),
      null,
      NOW,
    );
    expect(accounts.map((account) => account.name)).toEqual(["ada@example.edu", "Lumid"]);
    expect(accounts[0].problem).toBeNull();
    expect(accounts[1]).toMatchObject({
      key: "provider:lumid",
      problem: { text: "Token not accepted", when: "Last worked 1 minute ago" },
    });
  });

  it("keeps a provider's problem on a card that has no success time", () => {
    const [card] = buildAccounts(
      response([providerBucket([win({})], { health: { stale: true, last_success_at: null } })], [status({ error_counts: { network: 1 } })]),
      null,
      NOW,
    );
    expect(card.problem?.text).toBe("Unreachable");
  });

  it("keeps a provider's problem on a card when the attempt time is unknown", () => {
    const [card] = buildAccounts(
      response([providerBucket([win({})])], [status({ error_counts: { network: 1 }, last_attempt_at: null })]),
      null,
      NOW,
    );
    expect(card.problem?.text).toBe("Unreachable");
  });

  it("adds a problem-only card for a provider with a problem and no account, after the cards", () => {
    const accounts = buildAccounts(
      response(
        [sessionBucket("a", [win({ used_percent: 5 })])],
        [
          status({ provider_id: "lab", provider_label: "Lumid (lab)", error_counts: { missing_token: 1 } }),
          status({ provider_id: "quiet", provider_label: "Quiet" }),
          status({ provider_id: "off", provider_label: "Off", enabled: false, error_counts: { network: 1 } }),
        ],
      ),
      null,
      NOW,
    );
    expect(accounts.map((account) => account.name)).toEqual(["a", "Lumid (lab)"]);
    const [, alone] = accounts;
    expect(alone).toMatchObject({
      key: "provider:lab",
      windows: [],
      sessionRef: null,
      problem: { text: "Token missing", severity: "hard", when: "Last worked 3 days ago" },
    });
  });

  it("is empty for no buckets and no problems", () => {
    expect(buildAccounts(response([], [status()]), null, NOW)).toEqual([]);
  });
});

describe("accountSessions", () => {
  const sessions = [
    session("old", { last_event_at: "2026-12-06T10:00:00Z" }),
    session("new", { last_event_at: "2026-12-07T11:00:00Z" }),
    session("exited", { status: "exited", last_event_at: "2026-12-07T11:30:00Z" }),
    session("other"),
    session("viaProvider", {
      usage_limit_source: "usage_provider",
      usage_provider_id: "lumid",
      usage_provider_account_key: "acct",
    }),
    session("otherAccount", {
      usage_limit_source: "usage_provider",
      usage_provider_id: "lumid",
      usage_provider_account_key: "elsewhere",
    }),
    session("otherProvider", {
      usage_limit_source: "usage_provider",
      usage_provider_id: "acme",
      usage_provider_account_key: "acct",
    }),
    session("pluginWithKeys", {
      usage_limit_source: "plugin",
      usage_provider_id: "lumid",
      usage_provider_account_key: "acct",
    }),
    session("viaProviderExited", {
      status: "exited",
      usage_limit_source: "usage_provider",
      usage_provider_id: "lumid",
      usage_provider_account_key: "acct",
    }),
  ];

  it("lists a session bucket's ids that have not exited, newest first, skipping ids the list does not carry", () => {
    const found = accountSessions(
      { sessionRef: { kind: "ids", ids: ["old", "new", "exited", "assistant-not-listed"] } },
      sessions,
    );
    expect(found.map((entry) => entry.id)).toEqual(["new", "old"]);
  });

  it("lists a provider account's sessions by the three provider fields", () => {
    const found = accountSessions(
      {
        sessionRef: {
          kind: "provider",
          selection: { source: "usage_provider", providerId: "lumid", accountKey: "acct" },
        },
      },
      sessions,
    );
    expect(found.map((entry) => entry.id)).toEqual(["viaProvider"]);
  });

  it("lists none for an account with no reference", () => {
    expect(accountSessions({ sessionRef: null }, sessions)).toEqual([]);
  });
});

describe("foldedSessions", () => {
  const many = (count: number) => Array.from({ length: count }, (_, index) => session(`s${index}`));

  it("shows every session up to the fold and offers no fold", () => {
    const folded = foldedSessions(many(SESSION_FOLD), false);
    expect(folded.shown).toHaveLength(SESSION_FOLD);
    expect(folded.foldable).toBe(false);
  });

  it("folds a longer list to the first rows until expanded", () => {
    const list = many(SESSION_FOLD + 3);
    expect(foldedSessions(list, false)).toMatchObject({ foldable: true });
    expect(foldedSessions(list, false).shown).toEqual(list.slice(0, SESSION_FOLD));
    expect(foldedSessions(list, true).shown).toEqual(list);
    expect(foldedSessions(list, true).foldable).toBe(true);
  });
});
