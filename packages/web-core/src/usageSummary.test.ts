import { describe, expect, it } from "vitest";

import type { BackendCatalog } from "./backends";
import type {
  BoardChannel,
  MessageSchedule,
  ProviderUsageDashboardBucket,
  ProviderUsageStatus,
  ScheduledSession,
  SessionUsageDashboardBucket,
  UsageDashboardBucket,
  UsageWindow,
} from "./types";
import {
  accountSource,
  accountWindows,
  bucketPeak,
  findUsageWindow,
  formatResetsIn,
  formatShortWhen,
  mostConstrainedWindow,
  orderBucketsWorstFirst,
  overallUsageTone,
  providerHealthLine,
  shortWindowLabel,
  summarizeChannels,
  summarizeScheduled,
  unresolvedProviderHealth,
} from "./usageSummary";

const NOW = Date.parse("2026-11-24T12:00:00Z");
const window = (overrides: Partial<UsageWindow>): UsageWindow => ({
  id: "w",
  label: "5h",
  used_percent: 10,
  ...overrides,
});

function sessionBucket(
  accountLabel: string,
  windows: UsageWindow[],
): SessionUsageDashboardBucket {
  return {
    origin: "session",
    backend: "claude_code",
    account_key: accountLabel,
    account_label: accountLabel,
    snapshot: { windows },
  } as unknown as SessionUsageDashboardBucket;
}

function providerBucket(providerId: string, stale = false): ProviderUsageDashboardBucket {
  return {
    origin: "provider",
    provider_id: providerId,
    provider_label: "Lumid",
    account_key: providerId,
    account_label: "Lumid",
    snapshot: { windows: [window({ label: "week", used_percent: 1 })] },
    health: { stale },
  } as unknown as ProviderUsageDashboardBucket;
}

const status = (errors: Record<string, number>): ProviderUsageStatus => ({
  provider_id: "lumid",
  provider_type: "lumid",
  provider_label: "Lumid",
  enabled: true,
  stale: false,
  result_counts: {},
  error_counts: errors,
});

describe("usage windows", () => {
  it("finds the short window by minutes or label and the weekly one by label, 7d or minutes", () => {
    const bucket = sessionBucket("Max", [
      window({ label: "primary", window_minutes: 300 }),
      window({ label: "weekly cap", window_minutes: null, used_percent: 30 }),
    ]);
    expect(findUsageWindow(bucket, "short")?.window_minutes).toBe(300);
    expect(findUsageWindow(bucket, "weekly")?.used_percent).toBe(30);
    expect(findUsageWindow(sessionBucket("x", []), "short")).toBeNull();
    expect(
      findUsageWindow(sessionBucket("x", [window({ label: "x", window_minutes: 10080 })]), "weekly"),
    ).not.toBeNull();
    expect(findUsageWindow(sessionBucket("x", [window({ label: "5h", window_minutes: null })]), "short")).not.toBeNull();
  });

  it.each([
    ["3h", 180, "3h", "3H"],
    ["4h", 240, "4h", "4H"],
    ["5h", 300, "5h", "5H"],
    ["6h", 360, "6h", "6H"],
    ["90m", 90, "90m", "90M"],
  ])("takes a %s window as the short one and names it by its length", (label, minutes, short, reading) => {
    const bucket = sessionBucket("x", [
      window({ id: "short", label, window_minutes: minutes, used_percent: 16 }),
      window({ id: "week", label: "7d", window_minutes: 10080, used_percent: 6 }),
    ]);
    const found = findUsageWindow(bucket, "short");
    expect(found?.id).toBe("short");
    expect(shortWindowLabel(found)).toBe(short);
    expect(accountWindows(bucket, NOW).map((r) => [r.kind, r.label, r.percent])).toEqual([
      ["short", reading, 16],
      ["weekly", "WK", 6],
    ]);
  });

  it("names a short window by its label when it reports no minutes", () => {
    expect(shortWindowLabel(window({ label: "90m", window_minutes: null }))).toBe("90m");
    expect(shortWindowLabel(window({ label: "5H", window_minutes: undefined }))).toBe("5h");
  });

  it("keeps the 5h placeholder while an account has no short window", () => {
    expect(shortWindowLabel(null)).toBe("5h");
    const weeklyOnly = sessionBucket("x", [window({ label: "7d", window_minutes: 10080 })]);
    expect(findUsageWindow(weeklyOnly, "short")).toBeNull();
    expect(accountWindows(weeklyOnly, NOW).map((r) => r.label)).toEqual(["WK"]);
  });

  it("never takes a day-long or longer window for the short one", () => {
    const bucket = sessionBucket("x", [window({ label: "24h", window_minutes: 1440 })]);
    expect(findUsageWindow(bucket, "short")).toBeNull();
  });

  it("never takes a scoped window for the account's own, wherever it sits", () => {
    const own = [
      window({ id: "short", label: "4h", window_minutes: 240, used_percent: 16 }),
      window({ id: "week", label: "7d", window_minutes: 10080, used_percent: 6 }),
    ];
    const scoped = [
      window({ id: "short-opus", label: "4h Opus", window_minutes: 240, used_percent: 2, scope: "Opus" }),
      window({ id: "week-opus", label: "Weekly Opus", window_minutes: 10080, used_percent: 1, scope: "Opus" }),
      window({ id: "opus", label: "Opus", window_minutes: 10080, scope: "Opus" }),
      window({ id: "review", label: "Code review 5h", window_minutes: 300, scope: "Code review" }),
    ];
    for (const windows of [[...own, ...scoped], [...scoped, ...own], [...scoped].reverse().concat(own)]) {
      const bucket = sessionBucket("x", windows);
      expect(findUsageWindow(bucket, "short")?.id).toBe("short");
      expect(findUsageWindow(bucket, "weekly")?.id).toBe("week");
      expect(accountWindows(bucket, NOW).map((r) => [r.label, r.percent])).toEqual([
        ["4H", 16],
        ["WK", 6],
      ]);
    }
  });

  it("leaves an account with only scoped windows without a short or weekly one", () => {
    // Codex without a top-level window: its code review limit is not the account's.
    const bucket = sessionBucket("x", [
      window({ id: "review", label: "Code review 5h", window_minutes: 300, scope: "Code review" }),
      window({ id: "review-week", label: "Code review Weekly", window_minutes: 10080, scope: "Code review" }),
    ]);
    expect(findUsageWindow(bucket, "short")).toBeNull();
    expect(findUsageWindow(bucket, "weekly")).toBeNull();
  });

  it("orders accounts worst-first by their peak window", () => {
    const low = sessionBucket("low", [window({ used_percent: 20 })]);
    const high = sessionBucket("high", [window({ used_percent: 20 }), window({ label: "week", used_percent: 80 })]);
    expect(bucketPeak(high)).toBe(80);
    expect(orderBucketsWorstFirst([low, high]).map((b) => b.account_label)).toEqual(["high", "low"]);
  });

  it("names the agent or provider unless it repeats the account's name", () => {
    const provider = providerBucket("lumid");
    expect(accountSource({ ...provider, account_label: "ada@example.com" }, null)).toBe("Lumid");
    expect(accountSource(providerBucket("lumid", true), null)).toBeNull();
    expect(accountSource(sessionBucket("Max", []), null)).toBe("Claude Code");
    expect(accountSource(sessionBucket("Claude Code", []), null)).toBeNull();
  });

  it("uses the catalog's label for a session source", () => {
    const catalog = {
      byId: (id: string) => (id === "custom_agent" ? { id, label: "Custom Agent" } : undefined),
    } as unknown as BackendCatalog;
    const bucket = { ...sessionBucket("ada@example.com", [window({ label: "5h", used_percent: 50 })]), backend: "custom_agent" };
    expect(accountSource(bucket, catalog)).toBe("Custom Agent");
    expect(mostConstrainedWindow([bucket], catalog, NOW)).toMatchObject({ source: "Custom Agent" });
  });

  it("breaks a tie across accounts for the 5h window, whatever the order", () => {
    const week = sessionBucket("Codex Pro", [window({ label: "week", used_percent: 77 })]);
    const fiveHour = sessionBucket("Claude Max", [window({ label: "5h", used_percent: 77 })]);
    expect(mostConstrainedWindow([week, fiveHour], null, NOW)).toMatchObject({
      label: "5H",
      accountLabel: "Claude Max",
      source: "Claude Code",
    });
    expect(mostConstrainedWindow([fiveHour, week], null, NOW)).toMatchObject({ label: "5H", accountLabel: "Claude Max" });
  });

  it("returns the tightest account's source, or null when it repeats the name", () => {
    const snapshot = { source_id: "ocgo", updated_at: "", windows: [window({ label: "Monthly", used_percent: 82 })] };
    const provider = { ...providerBucket("ocgo"), provider_label: "OpenCode Go", account_label: "ada@example.com", snapshot };
    expect(mostConstrainedWindow([provider], null, NOW)).toMatchObject({
      accountLabel: "ada@example.com",
      source: "OpenCode Go",
    });
    const fallback = { ...provider, account_label: "OpenCode Go" };
    expect(mostConstrainedWindow([fallback], null, NOW)).toMatchObject({
      accountLabel: "OpenCode Go",
      source: null,
    });
  });

  it("picks the most constrained window across accounts, the 5h window on a tie", () => {
    const max = sessionBucket("Claude Max", [
      window({ label: "5h", used_percent: 77, resets_at: new Date(NOW + 72 * 60_000).toISOString() }),
      window({ label: "week", used_percent: 16 }),
    ]);
    const codex = sessionBucket("Codex Pro", [
      window({ label: "5h", used_percent: 24 }),
      window({ label: "week", used_percent: 77 }),
    ]);
    const pick = mostConstrainedWindow([max, codex], null, NOW);
    expect(pick).toMatchObject({
      accountLabel: "Claude Max",
      label: "5H",
      percent: 77,
      tone: "warn",
      resetsIn: "1h 12m",
    });
    expect(mostConstrainedWindow([], null)).toBeNull();
    expect(mostConstrainedWindow([sessionBucket("x", [])], null)).toBeNull();
  });

  it("reads a monthly account window apart from short and weekly, and only when present", () => {
    const bucket = sessionBucket("Go", [
      window({ id: "rolling", label: "5h", window_minutes: 300, used_percent: 1 }),
      window({ id: "weekly", label: "Weekly", window_minutes: 10080, used_percent: 11 }),
      window({ id: "monthly", label: "Monthly", window_minutes: null, used_percent: 5 }),
    ]);
    expect(findUsageWindow(bucket, "monthly")?.id).toBe("monthly");
    expect(
      findUsageWindow(sessionBucket("x", [window({ label: "30d", window_minutes: null })]), "monthly"),
    ).not.toBeNull();
    expect(
      findUsageWindow(sessionBucket("x", [window({ label: "Monthly", window_minutes: null, scope: "Opus" })]), "monthly"),
    ).toBeNull();
    expect(accountWindows(bucket, NOW).map((r) => [r.kind, r.label, r.percent])).toEqual([
      ["short", "5H", 1],
      ["weekly", "WK", 11],
      ["monthly", "MO", 5],
    ]);
    const noMonthly = sessionBucket("Max", [
      window({ label: "5h", used_percent: 40 }),
      window({ label: "week", used_percent: 95 }),
    ]);
    expect(accountWindows(noMonthly, NOW).map((r) => r.label)).toEqual(["5H", "WK"]);
  });

  it("counts a monthly window in the tightest limit, a tie going to the shorter", () => {
    const go = sessionBucket("OpenCode Go", [
      window({ label: "5h", used_percent: 1 }),
      window({ label: "Weekly", used_percent: 11 }),
      window({ label: "Monthly", used_percent: 95 }),
    ]);
    expect(mostConstrainedWindow([go], null, NOW)).toMatchObject({ label: "MO", accountLabel: "OpenCode Go", percent: 95 });
    const monthlyTie = sessionBucket("Go", [window({ label: "Monthly", used_percent: 80 })]);
    const weeklyTie = sessionBucket("Max", [window({ label: "Weekly", used_percent: 80 })]);
    expect(mostConstrainedWindow([monthlyTie, weeklyTie], null, NOW)).toMatchObject({ label: "WK" });
    expect(mostConstrainedWindow([weeklyTie, monthlyTie], null, NOW)).toMatchObject({ label: "WK" });
    const shortTie = sessionBucket("Claude", [window({ label: "5h", used_percent: 80 })]);
    expect(mostConstrainedWindow([monthlyTie, shortTie], null, NOW)).toMatchObject({ label: "5H" });
  });

  it("reads each window an account reports", () => {
    const bucket = sessionBucket("Max", [
      window({ label: "5h", used_percent: 40, resets_at: new Date(NOW + 5 * 60_000).toISOString() }),
      window({ label: "week", used_percent: 95, reset_description: "Mon" }),
    ]);
    expect(accountWindows(bucket, NOW)).toEqual([
      { kind: "short", label: "5H", percent: 40, tone: "good", resetsIn: "5m" },
      { kind: "weekly", label: "WK", percent: 95, tone: "danger", resetsIn: "Mon" },
    ]);
    expect(accountWindows(sessionBucket("none", []), NOW)).toEqual([]);
  });

  it("says how long until a reset", () => {
    const at = (minutes: number) => new Date(NOW + minutes * 60_000).toISOString();
    expect(formatResetsIn(at(0.2), NOW)).toBe("1m");
    expect(formatResetsIn(at(42), NOW)).toBe("42m");
    expect(formatResetsIn(at(72), NOW)).toBe("1h 12m");
    expect(formatResetsIn(at(120), NOW)).toBe("2h");
    expect(formatResetsIn(at(60 * 28), NOW)).toBe("1d 4h");
    expect(formatResetsIn(at(60 * 48), NOW)).toBe("2d");
    expect(formatResetsIn(at(-5), NOW)).toBeNull();
    expect(formatResetsIn(null, NOW)).toBeNull();
    expect(formatResetsIn("nonsense", NOW)).toBeNull();
  });
});

describe("provider health", () => {
  it("reports the worst error, hard failures first", () => {
    expect(providerHealthLine(status({}))).toBeNull();
    expect(providerHealthLine(status({ usage_unavailable: 2, network: 1 }))).toEqual({
      text: "Lumid · unreachable",
      danger: true,
    });
    expect(providerHealthLine(status({ permission_denied: 1 }))).toEqual({
      text: "Lumid · permission denied",
      danger: false,
    });
    expect(providerHealthLine(status({ weird: 1 }))).toEqual({ text: "Lumid · error", danger: true });
  });

  it("lists only providers without a bucket", () => {
    const buckets: UsageDashboardBucket[] = [providerBucket("lumid")];
    expect(unresolvedProviderHealth(buckets, [status({ network: 1 })])).toEqual([]);
    expect(unresolvedProviderHealth([], [status({ network: 1 })])).toHaveLength(1);
  });

  it("escalates the overall tone", () => {
    const warn = [sessionBucket("a", [window({ used_percent: 75 })])];
    const ok = [sessionBucket("a", [window({ used_percent: 5 })])];
    const crit = [sessionBucket("a", [window({ used_percent: 95 })])];
    expect(overallUsageTone(ok, [])).toBe("good");
    expect(overallUsageTone(warn, [])).toBe("warn");
    expect(overallUsageTone(crit, [])).toBe("danger");
    expect(overallUsageTone(ok, [{ text: "x", danger: false }])).toBe("warn");
    expect(overallUsageTone(ok, [{ text: "x", danger: true }])).toBe("danger");
  });
});

describe("scheduled summary", () => {
  const at = (minutes: number) => new Date(NOW + minutes * 60_000).toISOString();

  it("formats the time until a run", () => {
    expect(formatShortWhen(null)).toBe("queued");
    expect(formatShortWhen("nonsense")).toBe("queued");
    expect(formatShortWhen(at(-1), NOW)).toBe("due");
    expect(formatShortWhen(at(14), NOW)).toBe("in 14m");
    expect(formatShortWhen(at(150), NOW)).toBe("in 2h");
    expect(formatShortWhen(at(60 * 49), NOW)).toBe("in 2d");
  });

  it("merges pending launches and messages soonest first and counts the overflow", () => {
    const launch = (id: string, minutes: number, overrides: Partial<ScheduledSession> = {}) =>
      ({
        id,
        backend: "codex",
        cwd: "/repo",
        status: "pending",
        scheduled_at: at(minutes),
        ...overrides,
      }) as ScheduledSession;
    const message = (id: string, minutes: number | null, overrides: Partial<MessageSchedule> = {}) =>
      ({
        id,
        session_id: "s1",
        text: "Re-run e2e",
        status: "pending",
        scheduled_at: minutes === null ? null : at(minutes),
        ...overrides,
      }) as MessageSchedule;

    const summary = summarizeScheduled(
      [launch("a", 600, { cron: "0 2 * * *", title: "Dependabot sweep" }), launch("done", 1, { status: "launched" })],
      [message("m1", 30), message("m2", null), message("m3", 90, { status: "cancelled" })],
      new Map([["s1", "Fix race"]]),
      2,
      NOW,
    );
    expect(summary.queued).toBe(3);
    expect(summary.overflow).toBe(1);
    expect(summary.items.map((item) => item.key)).toEqual(["message:m1", "launch:a"]);
    expect(summary.items[0]).toMatchObject({ target: "Fix race", whenLabel: "in 30m", kind: "message" });
    expect(summary.items[1]).toMatchObject({ target: "Dependabot sweep", recurring: true, preview: "/repo" });
    expect(summary.total).toBe(5);
  });

  it("labels a when-idle message by its trigger, not its queue time", () => {
    const idle = { id: "m1", session_id: "s1", text: "after", status: "pending", trigger: "idle", scheduled_at: at(-30) } as MessageSchedule;
    const summary = summarizeScheduled([], [idle], new Map(), 3, NOW);
    expect(summary.items[0]).toMatchObject({ whenLabel: "when idle", when: null });
  });
});

describe("channel summary", () => {
  it("counts channels and posts and keeps the most recent few", () => {
    const channels: BoardChannel[] = [
      { channel: "a", entry_count: 2, last_created_at: "2026-11-24T10:00:00Z" },
      { channel: "b", entry_count: 3, last_created_at: "2026-11-24T11:00:00Z" },
      { channel: "c", entry_count: 1, last_created_at: "" },
      { channel: "d", entry_count: 4, last_created_at: "2026-11-23T11:00:00Z" },
    ];
    const summary = summarizeChannels(channels);
    expect(summary).toMatchObject({ channels: 4, posts: 10, lastActivity: "2026-11-24T11:00:00Z" });
    expect(summary.top.map((c) => c.channel)).toEqual(["a", "b", "c"]);
    expect(summarizeChannels([])).toMatchObject({ channels: 0, posts: 0, lastActivity: null });
  });
});
