import { describe, expect, it } from "vitest";

import type { BackendCapabilities, BackendModelOption, SessionLaunchSettings, TransportSettingsOption, UsageProviderOption } from "../types";
import { PLUGIN_SELECTION } from "../usageLimitSource";
import { settingsErrorMessage, settingsFieldGates, shownApplyError, type SettingsFieldGateOptions, type SettingsFieldGateState } from "./settingsFields";

type SettingsFieldGateInput = SettingsFieldGateState & SettingsFieldGateOptions;

const caps = (patch: Partial<BackendCapabilities> = {}): BackendCapabilities =>
  ({
    supports_set_permission_mode_inline: true,
    supports_set_permission_mode_with_restart: false,
    supports_set_model_inline: true,
    supports_set_model_with_restart: false,
    supports_set_effort_inline: true,
    supports_set_effort_with_restart: false,
    ...patch,
  }) as BackendCapabilities;

const launchSettings = (patch: Partial<SessionLaunchSettings> = {}): SessionLaunchSettings =>
  ({
    account_profiles: [],
    supports_custom_args: false,
    supports_config_overrides: false,
    supports_account_profile_with_restart: false,
    supports_launch_settings_with_restart: true,
    supports_transport_switch_with_restart: false,
    transport_options: [],
    ...patch,
  }) as SessionLaunchSettings;

const model = (id: string, efforts?: string[] | null): BackendModelOption => ({ id, label: id, supported_efforts: efforts });
const provider = { id: "lumid", label: "Lumid", type: "lumid", accounts: [], status: {} } as unknown as UsageProviderOption;
const option = (id: string, profile: boolean): TransportSettingsOption => ({
  id,
  supports_launch_settings_with_restart: true,
  supports_account_profile_with_restart: profile,
  supports_custom_args: true,
  supports_config_overrides: false,
});

const input = (patch: Partial<SettingsFieldGateInput> = {}): SettingsFieldGateInput => ({
  caps: caps(),
  launchSettings: launchSettings(),
  transportOptions: [],
  transport: "claude_tty",
  transportChanged: false,
  models: [model("opus", ["low", "high"]), model("haiku", [])],
  effortLevels: ["low", "medium", "high"],
  model: "opus",
  effort: "high",
  usageProviderOptions: [],
  usageSelection: PLUGIN_SELECTION,
  launchFieldsAvailable: true,
  launchFieldsDisabledReason: null,
  session: { transport: "claude_tty" },
  openedTransport: "claude_tty",
  permissionModes: [{ id: "auto", label: "Auto" }],
  isAssistant: false,
  ...patch,
});

const gates = (patch?: Partial<SettingsFieldGateInput>) => {
  const all = input(patch);
  return settingsFieldGates(all, all);
};

describe("tuning fields", () => {
  it("shows each knob its transport can apply, inline or with a restart", () => {
    expect(gates()).toMatchObject({ showPermission: true, showModel: true, showEffort: true });
    const restartOnly = caps({
      supports_set_permission_mode_inline: false,
      supports_set_permission_mode_with_restart: true,
      supports_set_model_inline: false,
      supports_set_model_with_restart: true,
      supports_set_effort_inline: false,
      supports_set_effort_with_restart: true,
    });
    expect(gates({ caps: restartOnly })).toMatchObject({ showPermission: true, showModel: true, showEffort: true });
  });

  it.each([
    ["permission", "supports_set_permission_mode", { showPermission: true, showModel: false, showEffort: false }],
    ["model", "supports_set_model", { showPermission: false, showModel: true, showEffort: false }],
    ["effort", "supports_set_effort", { showPermission: false, showModel: false, showEffort: true }],
  ] as const)("shows only the %s knob when only its capability is set", (_name, prefix, expected) => {
    const off = caps({ supports_set_permission_mode_inline: false, supports_set_model_inline: false, supports_set_effort_inline: false });
    for (const suffix of ["_inline", "_with_restart"]) {
      const only = { ...off, [`${prefix}${suffix}`]: true } as BackendCapabilities;
      expect(gates({ caps: only })).toMatchObject(expected);
    }
  });

  it("shows model and effort for a session on the default model, which has no selection", () => {
    expect(gates({ model: null, effort: null }).showModel).toBe(true);
    expect(gates({ model: null, effort: null }).showEffort).toBe(true);
  });

  it("hides a knob the transport cannot apply, and all while the capabilities are unknown", () => {
    const none = caps({ supports_set_model_inline: false, supports_set_effort_inline: false, supports_set_permission_mode_inline: false });
    expect(gates({ caps: none })).toMatchObject({ showPermission: false, showModel: false, showEffort: false });
    expect(gates({ caps: undefined })).toMatchObject({ showPermission: false, showModel: false, showEffort: false });
  });

  it("hides permission mode where the agent has no modes", () => {
    expect(gates({ permissionModes: [] }).showPermission).toBe(false);
  });

  it("hides tuning while an interface switch is staged", () => {
    expect(gates({ transportChanged: true })).toMatchObject({ showPermission: false, showModel: false, showEffort: false });
  });

  it("shows model and effort for a value the agent does not list, but not with nothing to pick", () => {
    expect(gates({ models: [], model: "custom" }).showModel).toBe(true);
    expect(gates({ models: [], model: null }).showModel).toBe(false);
    expect(gates({ models: [model("haiku", [])], model: "haiku", effort: "high" }).showEffort).toBe(true);
    expect(gates({ models: [model("haiku", [])], model: "haiku", effort: null }).showEffort).toBe(false);
  });
});

describe("effortOptions", () => {
  it("is the chosen model's own levels", () => {
    expect(gates().effortOptions).toEqual(["low", "high"]);
    expect(gates({ model: "haiku" }).effortOptions).toEqual([]);
  });

  it("is the agent's whole vocabulary for a model with unknown levels", () => {
    expect(gates({ models: [model("opus", null)] }).effortOptions).toEqual(["low", "medium", "high"]);
  });

  it("is the union of every model's levels with no model chosen, without falling back to the default", () => {
    expect(gates({ model: null }).effortOptions).toEqual(["low", "high"]);
    expect(gates({ model: null, models: [model("a", ["low"]), model("b", ["low", "max"])] }).effortOptions).toEqual(["low", "max"]);
  });

  it("is that of the row a saved pick is equivalent to", () => {
    const saved = (id: string, efforts: string[]) => [{ ...model(id, efforts), equivalent_ids: [`${id}[1m]`] }, model("other", ["max"])];
    expect(gates({ models: saved("opus", ["low", "high"]), model: "opus[1m]" })).toMatchObject({
      showModel: true,
      showEffort: true,
      effortOptions: ["low", "high"],
    });
    expect(gates({ models: saved("haiku", []), model: "haiku[1m]", effort: null })).toMatchObject({
      showModel: true,
      showEffort: false,
      effortOptions: [],
    });
  });
});

describe("account profile", () => {
  const withProfiles = (flag: boolean) => launchSettings({ account_profiles: [{ id: "work", label: "Work", config_dir_key: "K" }], supports_account_profile_with_restart: flag });

  it("shows where the session can switch profile", () => {
    expect(gates({ launchSettings: withProfiles(true) }).showAccountProfile).toBe(true);
    expect(gates({ launchSettings: withProfiles(false) }).showAccountProfile).toBe(false);
    expect(gates({ launchSettings: launchSettings({ supports_account_profile_with_restart: true }) }).showAccountProfile).toBe(false);
  });

  it("follows the staged interface's support while a switch is staged", () => {
    const settings = withProfiles(false);
    const options = [option("claude_tty", false), option("claude_cli", true)];
    expect(gates({ launchSettings: settings, transportOptions: options, transportChanged: true, transport: "claude_cli" }).showAccountProfile).toBe(true);
    expect(gates({ launchSettings: settings, transportOptions: options, transportChanged: true, transport: "claude_tty" }).showAccountProfile).toBe(false);
  });

  it("falls back to the loaded session's interface, then the opened one, to find the option", () => {
    const settings = withProfiles(false);
    const options = [option("claude_cli", true)];
    expect(gates({ launchSettings: settings, transportOptions: options, transportChanged: true, transport: null, session: { transport: "claude_cli" } }).showAccountProfile).toBe(true);
    expect(gates({ launchSettings: settings, transportOptions: options, transportChanged: true, transport: null, session: null, openedTransport: "claude_cli" }).showAccountProfile).toBe(true);
  });
});

describe("a staged assistant replacement", () => {
  const work = [{ id: "work", label: "Work", config_dir_key: "K" }];
  const current = launchSettings({ account_profiles: [{ id: "old", label: "Old", config_dir_key: "K" }], supports_account_profile_with_restart: false });
  const staged = (profiles = work) => gates({ launchSettings: current, replacementProfiles: profiles, isAssistant: true });

  it("lists the new agent's profiles, whether or not this one switches profile", () => {
    expect(staged().accountProfiles).toEqual(work);
    expect(staged().showAccountProfile).toBe(true);
    expect(staged([]).showAccountProfile).toBe(false);
  });

  it("offers no tuning, which the request does not carry", () => {
    const { showPermission, showModel, showEffort } = staged();
    expect([showPermission, showModel, showEffort]).toEqual([false, false, false]);
  });

  it("leaves the session's own fields without one", () => {
    const gate = gates({ launchSettings: current, replacementProfiles: null });
    expect(gate.accountProfiles).toEqual(current.account_profiles);
    expect(gate.showModel).toBe(true);
  });
});

describe("advanced fields", () => {
  const none = launchSettings({ supports_launch_settings_with_restart: false });
  const bare = { launchSettings: none, launchFieldsAvailable: false, launchFieldsDisabledReason: null };

  it("is hidden with nothing to edit", () => {
    expect(gates(bare).advancedVisible).toBe(false);
  });

  it.each([
    ["custom args", { launchSettings: launchSettings({ supports_custom_args: true, supports_launch_settings_with_restart: false }) }],
    ["config overrides", { launchSettings: launchSettings({ supports_config_overrides: true, supports_launch_settings_with_restart: false }) }],
    ["editable launch fields", { launchFieldsAvailable: true }],
    ["a reason the fields are locked", { launchFieldsDisabledReason: "Not yours" }],
    ["providers to read usage from", { usageProviderOptions: [provider] }],
  ])("shows for %s", (_name, patch) => {
    expect(gates({ ...bare, ...patch }).advancedVisible).toBe(true);
  });

  it("shows usage limits with no provider configured when the session already reads from one", () => {
    const selected = { source: "usage_provider" as const, providerId: "lumid", accountKey: "a" };
    expect(gates({ ...bare, usageSelection: selected })).toMatchObject({ usageSourceVisible: true, advancedVisible: true });
    expect(gates({ ...bare }).usageSourceVisible).toBe(false);
  });

  it("offers the assistant only the usage limit source", () => {
    expect(gates({ isAssistant: true, usageProviderOptions: [provider] })).toMatchObject({
      advancedVisible: true,
      usageSourceVisible: true,
      launchFieldsShown: false,
    });
    expect(gates({ isAssistant: true })).toMatchObject({ advancedVisible: false, usageSourceVisible: false, launchFieldsShown: false });
  });
});

describe("settingsErrorMessage", () => {
  it("words a request that never reached the server plainly, not as the browser does", () => {
    for (const browserText of ["Load failed", "Failed to fetch", "NetworkError when attempting to fetch resource."]) {
      expect(settingsErrorMessage(new TypeError(browserText), "failed to load settings")).toBe("Can't reach the server. Check the connection and try again.");
    }
  });

  it("keeps the text of a failure the server answered", () => {
    expect(settingsErrorMessage(new Error("session not found"), "failed to load settings")).toBe("session not found");
  });

  it("falls back for anything that is not an error with a message", () => {
    expect(settingsErrorMessage("nope", "failed to load settings")).toBe("failed to load settings");
    expect(settingsErrorMessage(new Error(""), "failed to apply settings")).toBe("failed to apply settings");
  });
});

describe("shownApplyError", () => {
  it("shows nothing without an apply error", () => {
    expect(shownApplyError(null, "Can't reach the server.", false)).toBeNull();
  });

  it("leaves out an apply error the load error above it repeats", () => {
    expect(shownApplyError("Can't reach the server.", "Can't reach the server.", false)).toBeNull();
  });

  it("shows one that differs from the load error, or where there is none", () => {
    expect(shownApplyError("model rejected", "Can't reach the server.", false)).toBe("model rejected");
    expect(shownApplyError("boom", null, false)).toBe("boom");
  });

  it("says so when an earlier step went through, even for a repeat", () => {
    expect(shownApplyError("boom", null, true)).toBe("Some changes were applied before this failed: boom");
    expect(shownApplyError("Can't reach the server.", "Can't reach the server.", true)).toBe("Some changes were applied before this failed: Can't reach the server.");
  });
});
