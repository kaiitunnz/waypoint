import { describe, expect, it } from "vitest";

import type { SessionLaunchSettings, SessionRecord } from "../types";
import { PLUGIN_SELECTION } from "../usageLimitSource";
import { settingsChanged, transportStaged, type SettingsDraft } from "./settingsChanged";

const session = (overrides: Partial<SessionRecord> = {}): SessionRecord =>
  ({
    id: "claude_code-0000abcd",
    backend: "claude_code",
    transport: "claude_tty",
    title: "Fix the retry loop",
    permission_mode: "default",
    model: "opus",
    effort: "high",
    account_profile_id: null,
    usage_limit_source: "plugin",
    ...overrides,
  }) as SessionRecord;

const launch = { args: ["--verbose"], config_overrides: ["a=1"] } as SessionLaunchSettings;

// The draft a person has not touched.
const untouched = (current: SessionRecord = session()): SettingsDraft => ({
  title: current.title,
  transport: current.transport,
  transportSwitchAvailable: true,
  permissionMode: current.permission_mode ?? null,
  model: current.model ?? null,
  effort: current.effort ?? null,
  accountProfileId: current.account_profile_id ?? null,
  usageSelection: PLUGIN_SELECTION,
  args: launch.args,
  config: launch.config_overrides,
  env: false,
});

const changedBy = (patch: Partial<SettingsDraft>, current: SessionRecord = session()) =>
  Object.entries(settingsChanged(current, launch, { ...untouched(current), ...patch }))
    .filter(([, flag]) => flag)
    .map(([name]) => name);

describe("settingsChanged", () => {
  it("flags nothing for a draft that matches the session", () => {
    expect(changedBy({})).toEqual([]);
  });

  it("flags each field the draft changes, and only that field", () => {
    expect(changedBy({ title: "Fix the loop" })).toEqual(["title"]);
    expect(changedBy({ permissionMode: "plan" })).toEqual(["permission"]);
    expect(changedBy({ model: "sonnet" })).toEqual(["model"]);
    expect(changedBy({ effort: "low" })).toEqual(["effort"]);
    expect(changedBy({ accountProfileId: "work" })).toEqual(["profile"]);
    expect(changedBy({ usageSelection: { source: "usage_provider", providerId: "p", accountKey: null } })).toEqual(["usage"]);
    expect(changedBy({ args: ["--verbose", "--debug"] })).toEqual(["args"]);
    expect(changedBy({ config: [] })).toEqual(["config"]);
    expect(changedBy({ env: true })).toEqual(["env"]);
    expect(changedBy({ transport: "claude_code" })).toEqual(["transport"]);
  });

  it("ignores a title that is blank, or only the session's own with its spaces trimmed", () => {
    expect(changedBy({ title: "   " })).toEqual([]);
    expect(changedBy({ title: "  Fix the retry loop " })).toEqual([]);
  });

  it("reads an unset value on the session and an unset one in the draft as the same", () => {
    const bare = session({ permission_mode: null, model: undefined, effort: null, account_profile_id: undefined });
    expect(changedBy({ permissionMode: null, model: null, effort: null, accountProfileId: null }, bare)).toEqual([]);
    expect(changedBy({ permissionMode: "plan", model: "opus", effort: "low", accountProfileId: "work" }, bare)).toEqual(["profile", "permission", "model", "effort"]);
  });

  it("compares the argument lists in order", () => {
    expect(changedBy({ args: [] })).toEqual(["args"]);
    expect(changedBy({ config: ["a=1", "b=2"] })).toEqual(["config"]);
    expect(changedBy({ args: ["--verbose"], config: ["a=1"] })).toEqual([]);
  });

  it("leaves the launch fields unflagged until the launch settings load", () => {
    const draft = { ...untouched(), args: ["--x"], config: ["y=1"] };
    expect(settingsChanged(session(), null, draft)).toMatchObject({ args: false, config: false });
  });

  it("reads the tuning fields as unchanged while an interface switch is staged, and the rest as they are", () => {
    const staged = { transport: "claude_code", permissionMode: "plan", model: "sonnet", effort: "low", title: "New", accountProfileId: "work", env: true, args: [], config: [] };
    expect(changedBy({ ...staged, usageSelection: { source: "usage_provider", providerId: "p", accountKey: null } })).toEqual(["title", "transport", "profile", "usage", "args", "config", "env"]);
  });

  it("flags nothing without a session", () => {
    expect(Object.values(settingsChanged(null, null, { ...untouched(), title: "x", permissionMode: "plan", usageSelection: { source: "usage_provider", providerId: "p", accountKey: null } }))).not.toContain(true);
  });
});

describe("transportStaged", () => {
  it("needs a switch the session can make, an interface picked and one that differs", () => {
    const current = session();
    expect(transportStaged(current, { transport: "claude_code", transportSwitchAvailable: true })).toBe(true);
    expect(transportStaged(current, { transport: "claude_tty", transportSwitchAvailable: true })).toBe(false);
    expect(transportStaged(current, { transport: null, transportSwitchAvailable: true })).toBe(false);
    expect(transportStaged(current, { transport: "claude_code", transportSwitchAvailable: false })).toBe(false);
    expect(transportStaged(null, { transport: "claude_code", transportSwitchAvailable: true })).toBe(false);
  });
});
