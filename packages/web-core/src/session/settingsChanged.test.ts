import { describe, expect, it } from "vitest";

import type { SessionLaunchSettings, SessionRecord } from "../types";
import { PLUGIN_SELECTION } from "../usageLimitSource";
import { pickModel, settingsApplyDisabled, settingsChanged, switchesBack, transportStaged, type SettingsDraft } from "./settingsChanged";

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
const picked = { source: "usage_provider" as const, providerId: "p", accountKey: null };

// The draft a person has not touched.
const untouched = (current: SessionRecord = session()): SettingsDraft => ({
  loaded: true,
  title: current.title,
  transport: current.transport,
  transportSwitchAvailable: true,
  permissionMode: current.permission_mode ?? null,
  model: current.model ?? null,
  switchBack: false,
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
    expect(changedBy({ usageSelection: picked })).toEqual(["usage"]);
    expect(changedBy({ args: ["--verbose", "--debug"] })).toEqual(["args"]);
    expect(changedBy({ config: [] })).toEqual(["config"]);
    expect(changedBy({ env: true })).toEqual(["env"]);
    expect(changedBy({ transport: "claude_code" })).toEqual(["transport"]);
  });

  it("switches back on a pick made while the agent ran another model, the chosen one's included", () => {
    const pick = pickModel("opus", "claude-opus-5");
    expect(switchesBack(pick, "claude-opus-5")).toBe(true);
    expect(changedBy({ model: pick.model, switchBack: switchesBack(pick, "claude-opus-5") })).toEqual(["model"]);
    // The switch has ended since, or the pick predates it.
    expect(switchesBack(pick, null)).toBe(false);
    expect(switchesBack(pickModel("opus", null), "claude-opus-5")).toBe(false);
  });

  it("flags the model for a switch back, though the draft holds the session's own", () => {
    expect(changedBy({ switchBack: true })).toEqual(["model"]);
    expect(changedBy({ switchBack: true, transport: "claude_code" })).toEqual(["transport"]);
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
    expect(changedBy({ ...staged, usageSelection: picked })).toEqual(["title", "transport", "profile", "usage", "args", "config", "env"]);
  });

  it("flags nothing until the settings have loaded, whatever the draft holds", () => {
    const edits = { transport: "claude_code", title: "New", accountProfileId: "work", usageSelection: picked, args: [], config: [], env: true };
    expect(changedBy({ ...edits, loaded: false })).toEqual([]);
    expect(changedBy(edits)).toEqual(["title", "transport", "profile", "usage", "args", "config", "env"]);
  });

  it("reads the tuning fields as unchanged before the settings load, though a blank draft differs from them", () => {
    const blank = { permissionMode: null, model: null, effort: null };
    expect(changedBy({ ...blank, loaded: false })).toEqual([]);
    expect(changedBy(blank)).toEqual(["permission", "model", "effort"]);
  });

  it("flags nothing without a session", () => {
    expect(Object.values(settingsChanged(null, null, { ...untouched(), title: "x", permissionMode: "plan", usageSelection: picked }))).not.toContain(true);
  });
});

describe("transportStaged", () => {
  it("needs a switch the session can make, an interface picked and one that differs", () => {
    const current = session();
    const draft = { loaded: true, transport: "claude_code", transportSwitchAvailable: true };
    expect(transportStaged(current, draft)).toBe(true);
    expect(transportStaged(current, { ...draft, transport: "claude_tty" })).toBe(false);
    expect(transportStaged(current, { ...draft, transport: null })).toBe(false);
    expect(transportStaged(current, { ...draft, transportSwitchAvailable: false })).toBe(false);
    expect(transportStaged(null, draft)).toBe(false);
  });

  it("stages nothing until the settings have loaded", () => {
    expect(transportStaged(session(), { loaded: false, transport: "claude_code", transportSwitchAvailable: true })).toBe(false);
  });
});

describe("settingsApplyDisabled", () => {
  const ready = { loaded: true, loading: false, applying: false, dirty: true };

  it("is open for a loaded draft with a change", () => {
    expect(settingsApplyDisabled(ready)).toBe(false);
  });

  it.each([{ loaded: false }, { loading: true }, { applying: true }, { dirty: false }])("is shut for %j, even beside a draft that reads as changed", (patch) => {
    expect(settingsApplyDisabled({ ...ready, ...patch })).toBe(true);
  });
});
