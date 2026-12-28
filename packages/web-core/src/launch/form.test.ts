import { describe, expect, it } from "vitest";

import { buildCatalog } from "../backends";
import { launchCatalogDescriptors } from "../test-helpers";
import type { AccountProfile, BackendModelListResponse, SessionPresetSpec, UsageProviderOption } from "../types";
import { PLUGIN_SELECTION } from "../usageLimitSource";
import {
  advancedOverrides,
  applyPresetSpec,
  applySessionSource,
  changeAgent,
  clampLaunchForm,
  createSessionRequest,
  effortOptionsFor,
  initialLaunchForm,
  launchCapabilities,
  launchUsage,
  presetSpecFromForm,
  resetAgentScope,
  scheduleLaunchRequest,
  withInheritedEnv,
  type LaunchFormContext,
  type LaunchFormState,
} from "./form";
import { addEnvEntry, editEnvValue, stageEnvRemoval, updateEnvEntry } from "./env";
import { sourceEnvEntries, type LaunchSession } from "./sessionSource";

const catalog = buildCatalog(launchCatalogDescriptors());
const context: LaunchFormContext = {
  catalog,
  launchableBackends: ["claude_code", "codex", "opencode"],
  defaultBackend: "claude_code",
  defaultLaunchEnvByBackend: {
    claude_code: { CLAUDE_HOME: "/c" },
    codex: { CODEX_HOME: "/x" },
    opencode: {},
  },
  accountProfilesByBackend: { claude_code: [{ id: "work", label: "Work" }] as never[] },
  usageProviderOptions: [],
};

const models: BackendModelListResponse = {
  backend: "claude_code",
  models: [
    { id: "opus", label: "Opus", supported_efforts: ["low", "high", "xhigh"] },
    { id: "haiku", label: "Haiku", supported_efforts: [] },
    { id: "sonnet", label: "Sonnet", supported_efforts: null },
  ],
  default_model_id: "opus",
  effort_levels: ["low", "medium", "high"],
} as unknown as BackendModelListResponse;

describe("initialLaunchForm", () => {
  it("starts on the agent's default interface and environment", () => {
    const state = initialLaunchForm("claude_code", "~/src", context);
    expect(state).toMatchObject({ backend: "claude_code", transport: "claude_tty", cwd: "~/src", permissionMode: "default" });
    expect(state.envEntries.map((entry) => [entry.key, entry.value])).toEqual([["CLAUDE_HOME", "/c"]]);
  });
});

describe("changeAgent", () => {
  it("clears what belongs to the old agent and keeps a shared interface", () => {
    const filled = {
      ...initialLaunchForm("claude_code", "~", context),
      transport: "tmux",
      model: "opus",
      effort: "high",
      accountProfileId: "work",
      title: "kept",
    };
    const next = changeAgent(filled, "codex", context);
    expect(next).toMatchObject({ backend: "codex", transport: "tmux", model: "", effort: "", accountProfileId: "", title: "kept" });
    expect(next.envEntries.map((entry) => entry.key)).toEqual(["CODEX_HOME"]);
  });

  it("moves to the new agent's default interface when the old one is not offered", () => {
    const next = changeAgent(initialLaunchForm("claude_code", "~", context), "codex", context);
    expect(next.transport).toBe("codex_app_server");
  });
});

describe("applyPresetSpec", () => {
  it("switches agent and fills every preset field in one step", () => {
    const state = { ...initialLaunchForm("claude_code", "~/a", context), title: "mine" };
    const next = applyPresetSpec(
      state,
      {
        backend: "codex",
        model: "gpt",
        effort: "high",
        permission_mode: "full_access",
        launch_env: { K: "v" },
        args: ["--a", "--b"],
        config_overrides: ["x=1"],
        usage_limit_source: "usage_provider",
        usage_provider_id: "lumid",
        usage_provider_account_key: "me",
      },
      context,
    );
    expect(next).toMatchObject({
      backend: "codex",
      transport: "codex_app_server",
      model: "gpt",
      effort: "high",
      permissionMode: "full_access",
      customArgsText: "--a\n--b",
      configOverridesText: "x=1",
      cwd: "~/a",
      title: "mine",
      usageChoice: { selection: { source: "usage_provider", providerId: "lumid", accountKey: "me" } },
    });
    expect(next.envEntries.map((entry) => [entry.key, entry.value])).toEqual([["K", "v"]]);
  });

  it("keeps the permission mode and interface a preset leaves unset", () => {
    const state = { ...initialLaunchForm("claude_code", "~", context), permissionMode: "auto", transport: "tmux" };
    const next = applyPresetSpec(state, { model: "opus" }, context);
    expect(next).toMatchObject({ permissionMode: "auto", transport: "tmux", usageChoice: null });
  });
});

describe("clampLaunchForm", () => {
  it("drops values the agent does not offer and returns the same state otherwise", () => {
    const state = initialLaunchForm("claude_code", "~", context);
    expect(clampLaunchForm(state, context, null)).toBe(state);
    const stale = { ...state, permissionMode: "plan", accountProfileId: "gone", transport: "codex_app_server" };
    expect(clampLaunchForm(stale, context, null)).toMatchObject({
      permissionMode: "default",
      accountProfileId: "",
      transport: "claude_tty",
    });
  });

  it("keeps an effort until the model list says it is unsupported", () => {
    const state = { ...initialLaunchForm("claude_code", "~", context), model: "haiku", effort: "high" };
    expect(clampLaunchForm(state, context, null).effort).toBe("high");
    expect(clampLaunchForm(state, context, models).effort).toBe("");
  });

  it("leaves an agent untouched until the catalog describes it", () => {
    const state = { ...initialLaunchForm("claude_code", "~", context), backend: "future", permissionMode: "odd" };
    expect(clampLaunchForm(state, { ...context, launchableBackends: [] }, null)).toBe(state);
  });
});

describe("effortOptionsFor", () => {
  it("reads the chosen or default model's levels", () => {
    expect(effortOptionsFor(null, "")).toEqual([]);
    expect(effortOptionsFor(models, "")).toEqual(["low", "high", "xhigh"]);
    expect(effortOptionsFor(models, "haiku")).toEqual([]);
    expect(effortOptionsFor(models, "sonnet")).toEqual(["low", "medium", "high"]);
  });

  it("offers every model's levels when there is no model to go by", () => {
    const noDefault = { ...models, default_model_id: null };
    expect(effortOptionsFor(noDefault, "custom")).toEqual(["low", "high", "xhigh"]);
  });
});

describe("launchCapabilities", () => {
  const caps = (backend: string, transport: string) =>
    launchCapabilities({ ...initialLaunchForm(backend, "~", context), transport }, context, models);

  it("shows the interface, account and permission controls only when offered", () => {
    expect(caps("claude_code", "claude_tty")).toMatchObject({ showInterface: true, showAccount: true, showPermission: true });
    expect(caps("opencode", "opencode_http")).toMatchObject({ showInterface: true, showAccount: false, showPermission: false });
  });

  it("hides model and effort when a terminal launch cannot carry them", () => {
    expect(caps("claude_code", "tmux")).toMatchObject({ modelSupported: true, effortSupported: true, showEffort: true });
    expect(caps("codex", "tmux")).toMatchObject({ modelSupported: true, effortSupported: false, showEffort: false });
    expect(caps("opencode", "tmux")).toMatchObject({ modelSupported: false, effortSupported: false });
    expect(caps("opencode", "opencode_http")).toMatchObject({ modelSupported: true, effortSupported: true });
  });

  it("shows both when an older catalog omits the terminal launch fields", () => {
    const old = launchCatalogDescriptors().map((descriptor) => ({
      ...descriptor,
      agent_capabilities: {
        ...descriptor.agent_capabilities,
        supports_terminal_launch_model: undefined,
        supports_terminal_launch_effort: undefined,
      },
    }));
    const oldContext = { ...context, catalog: buildCatalog(old) };
    const state = { ...initialLaunchForm("opencode", "~", oldContext), transport: "tmux" };
    expect(launchCapabilities(state, oldContext, null)).toMatchObject({ modelSupported: true, effortSupported: true });
  });
});

describe("launchable agents", () => {
  it("moves an agent the target cannot launch back to the default", () => {
    const opencode = changeAgent(initialLaunchForm("claude_code", "/w", context), "opencode", context);
    const target = { ...context, launchableBackends: ["claude_code", "codex"], defaultBackend: "codex" };
    const clamped = clampLaunchForm({ ...opencode, title: "T" }, target, null);
    expect(clamped).toMatchObject({ backend: "codex", transport: "codex_app_server", title: "T" });
    expect(clamped.envEntries.map((entry) => entry.key)).toEqual(["CODEX_HOME"]);
    expect(clampLaunchForm(clamped, target, null)).toBe(clamped);
  });

  it("waits while the launchable list is empty", () => {
    const state = changeAgent(initialLaunchForm("claude_code", "/w", context), "opencode", context);
    expect(clampLaunchForm(state, { ...context, launchableBackends: [] }, null).backend).toBe("opencode");
  });
});

describe("requests", () => {
  const state = {
    ...initialLaunchForm("opencode", "/w", context),
    transport: "tmux",
    model: "gemini",
    effort: "high",
    title: "T",
    customArgsText: " --a \n\n--b",
  };
  const caps = launchCapabilities(state, context, null);

  it("leaves out what a terminal launch cannot carry, everywhere it is sent", () => {
    expect(createSessionRequest(state, caps, "studio", "p1")).toMatchObject({
      backend: "opencode",
      cwd: "/w",
      launch_target_id: "studio",
      transport: "tmux",
      title: "T",
      model: null,
      effort: null,
      args: ["--a", "--b"],
      config_overrides: [],
      preset_id: "p1",
      source_mode: "managed",
    });
    expect(scheduleLaunchRequest(state, caps, "studio", "  go ", null)).toMatchObject({
      model: null,
      effort: null,
      initial_prompt: "go",
      launch_mode: "auto",
      launch_target_id: "studio",
    });
    expect(presetSpecFromForm(state, caps)).toMatchObject({ model: null, effort: null, backend: "opencode" });
  });

  it("sends this host as a null target", () => {
    expect(createSessionRequest(state, caps, "", null).launch_target_id).toBeNull();
    expect(scheduleLaunchRequest(state, caps, null, "", null).launch_target_id).toBeNull();
  });

  it("names the Advanced settings that are set", () => {
    const shown = { ...state, usageSelection: PLUGIN_SELECTION, usageDefault: PLUGIN_SELECTION };
    expect(advancedOverrides(shown, caps)).toEqual(["arguments"]);
    const busy = {
      ...shown,
      usageSelection: { source: "usage_provider" as const, providerId: "lumid", accountKey: "a" },
      envEntries: [{ id: 1, key: "A", value: "1" }],
    };
    expect(advancedOverrides(busy, caps)).toEqual(["usage", "environment", "arguments"]);
    expect(advancedOverrides({ ...shown, customArgsText: " " }, caps)).toEqual([]);
  });
});

describe("starting from a session", () => {
  const session: LaunchSession = {
    id: "s1",
    backend: "claude_code",
    transport: "claude_tty",
    model: "opus",
    effort: "high",
    permission_mode: "plan",
    args: ["--verbose"],
    config_overrides: ['a="b"'],
    account_profile_id: "work",
    usage_limit_source: "plugin",
    usage_provider_id: null,
    usage_provider_account_key: null,
  };
  const rows = sourceEnvEntries({ launch_env_keys: ["GH_TOKEN", "UV_CACHE_DIR"], protected_launch_env_keys: [] });
  const start = () => {
    const form = { ...initialLaunchForm("codex", "/home", context), title: "mine" };
    return withInheritedEnv(applySessionSource(form, session, context), "s1", rows);
  };

  it("fills what a preset fills from the session and keeps the folder and the title", () => {
    expect(start()).toMatchObject({
      backend: "claude_code",
      transport: "claude_tty",
      accountProfileId: "work",
      model: "opus",
      effort: "high",
      permissionMode: "plan",
      customArgsText: "--verbose",
      configOverridesText: 'a="b"',
      cwd: "/home",
      title: "mine",
      inheritFrom: "s1",
    });
  });

  it("takes nothing from the form it replaces: a session without a setting starts without it", () => {
    const bare: LaunchSession = {
      ...session,
      model: null,
      effort: null,
      permission_mode: null,
      args: [],
      config_overrides: [],
      account_profile_id: null,
      usage_limit_source: "plugin",
    };
    const preset: SessionPresetSpec = { backend: "claude_code", transport: "claude_tty", permission_mode: "auto", model: "haiku", effort: "low", account_profile_id: "work", args: ["--x"], config_overrides: ['k="v"'], usage_limit_source: "usage_provider", usage_provider_id: "lumid", usage_provider_account_key: "me", launch_env: { A: "1" } };
    for (const base of ["claude_code", "codex"] as const) {
      const form = applyPresetSpec(initialLaunchForm(base, "/home", context), preset, context);
      expect(applySessionSource(form, bare, context)).toMatchObject({
        backend: "claude_code",
        transport: "claude_tty",
        permissionMode: "default",
        model: "",
        effort: "",
        accountProfileId: "",
        customArgsText: "",
        configOverridesText: "",
        usageChoice: { selection: { source: "plugin" }, onProfile: "" },
        envEntries: [],
      });
    }
  });

  it("holds no variables until their rows arrive, and then only the session's", () => {
    const pending = applySessionSource(initialLaunchForm("codex", "/home", context), session, context);
    expect(pending.envEntries).toEqual([]);
    expect(start().envEntries.map((entry) => entry.key)).toEqual(["GH_TOKEN", "UV_CACHE_DIR"]);
  });

  it("drops late rows once the form has left the session", () => {
    const left = changeAgent(applySessionSource(initialLaunchForm("codex", "/home", context), session, context), "codex", context);
    expect(withInheritedEnv(left, "s1", rows)).toBe(left);
  });

  it("keeps the rows the person added before the read answered, after the inherited ones, with ids of their own", () => {
    const filled = applySessionSource(initialLaunchForm("codex", "/home", context), session, context);
    const added = updateEnvEntry(addEnvEntry(filled.envEntries), 1, { key: "FOO", value: "bar" });
    const form = withInheritedEnv({ ...filled, envEntries: added }, "s1", rows);
    expect(form.envEntries.map((entry) => entry.key)).toEqual(["GH_TOKEN", "UV_CACHE_DIR", "FOO"]);
    expect(new Set(form.envEntries.map((entry) => entry.id)).size).toBe(3);
    expect(form.envEntries[2].id).toBe(added[0].id);
    const request = createSessionRequest(form, launchCapabilities(form, context, null), null, null);
    expect(request.inherit_launch_env).toEqual({ session_id: "s1", keys: ["GH_TOKEN", "UV_CACHE_DIR"] });
    expect(request.launch_env).toEqual({ FOO: "bar" });
  });

  it("sends the kept keys, never a value, and the form's own values apart from them", () => {
    const form = start();
    const edited = { ...form, envEntries: editEnvValue(form.envEntries, 2, "/new") };
    const request = createSessionRequest(edited, launchCapabilities(edited, context, null), null, null);
    expect(request.inherit_launch_env).toEqual({ session_id: "s1", keys: ["GH_TOKEN"] });
    expect(request.launch_env).toEqual({ UV_CACHE_DIR: "/new" });
    expect(request.preset_id).toBeNull();
    const untouched = createSessionRequest(form, launchCapabilities(form, context, null), null, null);
    expect(untouched.inherit_launch_env).toEqual({ session_id: "s1", keys: ["GH_TOKEN", "UV_CACHE_DIR"] });
    expect(untouched.launch_env).toEqual({});
  });

  it("sends nothing to inherit once every row is removed", () => {
    let form = start();
    for (const entry of form.envEntries) form = { ...form, envEntries: stageEnvRemoval(form.envEntries, entry.id) };
    expect(createSessionRequest(form, launchCapabilities(form, context, null), null, null)).not.toHaveProperty("inherit_launch_env");
  });

  it("sends the same field with a schedule", () => {
    const form = start();
    const request = scheduleLaunchRequest(form, launchCapabilities(form, context, null), null, "go", null);
    expect(request.inherit_launch_env).toEqual({ session_id: "s1", keys: ["GH_TOKEN", "UV_CACHE_DIR"] });
  });

  it("leaves the inherited variables out of a preset saved from the form", () => {
    const form = { ...start(), envEntries: [...start().envEntries, { id: 9, key: "DEBUG", value: "1", added: true }] };
    expect(presetSpecFromForm(form, launchCapabilities(form, context, null)).launch_env).toEqual({ DEBUG: "1" });
  });

  it("counts the inherited rows as environment overrides", () => {
    const form = start();
    const shown = { ...form, ...launchUsage(form, context), usageDefault: PLUGIN_SELECTION, usageSelection: PLUGIN_SELECTION };
    expect(advancedOverrides(shown, launchCapabilities(form, context, null))).toContain("environment");
  });

  it("drops the inherited rows on an agent or target change and when a preset fills the form", () => {
    for (const next of [
      changeAgent(start(), "codex", context),
      resetAgentScope(start(), context),
      applyPresetSpec(start(), { backend: "claude_code", launch_env: { A: "1" } }, context),
    ]) {
      expect(next.inheritFrom).toBeNull();
      expect(next.envEntries.some((entry) => entry.inherited)).toBe(false);
    }
  });
});

describe("usage limit source", () => {
  const provider = (id: string, accounts: string[]): UsageProviderOption =>
    ({ id, label: id, accounts: accounts.map((key) => ({ account_key: key, account_label: key })) }) as UsageProviderOption;
  const profiles = [
    { id: "work", label: "Work", config_dir_key: "K", usage_provider: "lumid" },
    { id: "home", label: "Home", config_dir_key: "K" },
  ] as AccountProfile[];
  const withProviders = (lumid: string[] = ["me"]): LaunchFormContext => ({
    ...context,
    accountProfilesByBackend: { claude_code: profiles },
    usageProviderOptions: [provider("lumid", lumid), provider("ocgo", ["go"])],
  });
  const ctx = withProviders();
  const LUMID = { source: "usage_provider" as const, providerId: "lumid", accountKey: "me" };
  const OCGO = { source: "usage_provider" as const, providerId: "ocgo", accountKey: "go" };
  const on = (accountProfileId: string, extra: Partial<LaunchFormState> = {}): LaunchFormState => ({
    ...initialLaunchForm("claude_code", "~", ctx),
    accountProfileId,
    ...extra,
  });
  const requests = (state: LaunchFormState) => {
    const caps = launchCapabilities(state, ctx, null);
    return [createSessionRequest(state, caps, null, null), scheduleLaunchRequest(state, caps, null, "", null)];
  };
  const sent = (state: LaunchFormState) =>
    requests(state).map((request) => (request.usage_limit_source ? [request.usage_limit_source, request.usage_provider_id] : "omitted"));
  const preset = (spec: SessionPresetSpec, state = on("")) => applyPresetSpec(state, spec, ctx);
  const session = (fields: Partial<LaunchSession> = {}): LaunchSession => ({
    id: "s1",
    backend: "claude_code",
    transport: "claude_tty",
    model: null,
    effort: null,
    permission_mode: null,
    args: [],
    config_overrides: [],
    account_profile_id: "work",
    usage_limit_source: "plugin",
    usage_provider_id: null,
    usage_provider_account_key: null,
    ...fields,
  });

  it("shows the profile's default and leaves it to the server", () => {
    expect(launchUsage(on("work"), ctx)).toEqual({ selection: LUMID, fallback: LUMID });
    expect(sent(on("work"))).toEqual(["omitted", "omitted"]);
  });

  it("returns to the agent's readout on leaving the profile", () => {
    for (const next of ["", "home"]) expect(launchUsage(on(next), ctx).selection).toEqual(PLUGIN_SELECTION);
  });

  it("has no default while the provider reports no account or several", () => {
    for (const lumid of [[], ["me", "you"]]) {
      expect(launchUsage(on("work"), withProviders(lumid)).selection).toEqual(PLUGIN_SELECTION);
    }
  });

  it("sends a picked source, the agent's readout included, whatever the profile", () => {
    for (const profile of ["work", "home"]) {
      const picked = on(profile, { usageChoice: { selection: PLUGIN_SELECTION } });
      expect(launchUsage(picked, ctx).selection).toEqual(PLUGIN_SELECTION);
      expect(sent(picked)).toEqual([["plugin", null], ["plugin", null]]);
    }
  });

  it("takes no choice from a preset saved with the agent's readout", () => {
    const filled = preset({ account_profile_id: "work", usage_limit_source: "plugin" });
    expect(launchUsage(filled, ctx).selection).toEqual(LUMID);
    expect(sent(filled)).toEqual(["omitted", "omitted"]);
  });

  it("keeps a preset's provider, and sends an agent's readout picked over it", () => {
    const filled = preset({ account_profile_id: "work", usage_limit_source: "usage_provider", usage_provider_id: "ocgo", usage_provider_account_key: "go" });
    expect(launchUsage(filled, ctx).selection).toEqual(OCGO);
    expect(sent(filled)).toEqual([["usage_provider", "ocgo"], ["usage_provider", "ocgo"]]);
    // The server overlays the preset onto a request that says nothing, so the pick has to be said.
    const repicked = { ...filled, usageChoice: { selection: PLUGIN_SELECTION } };
    expect(sent(repicked)).toEqual([["plugin", null], ["plugin", null]]);
  });

  it("copies the session's source, the agent's readout included", () => {
    const copied = applySessionSource(on(""), session(), ctx);
    expect(launchUsage(copied, ctx)).toEqual({ selection: PLUGIN_SELECTION, fallback: LUMID });
    expect(sent(copied)).toEqual([["plugin", null], ["plugin", null]]);
    expect(launchUsage(applySessionSource(on(""), session({ usage_limit_source: "usage_provider", usage_provider_id: "ocgo", usage_provider_account_key: "go" }), ctx), ctx).selection).toEqual(OCGO);
  });

  it("holds a copied source only on the session's account", () => {
    const copied = applySessionSource(on(""), session(), ctx);
    expect(launchUsage({ ...copied, accountProfileId: "home" }, ctx).selection).toEqual(PLUGIN_SELECTION);
    expect(sent({ ...copied, accountProfileId: "home" })).toEqual(["omitted", "omitted"]);
    const provided = applySessionSource(on(""), session({ account_profile_id: null, usage_limit_source: "usage_provider", usage_provider_id: "ocgo", usage_provider_account_key: "go" }), ctx);
    expect(changeAgent(provided, "codex", ctx).usageChoice).toBeNull();
    expect(resetAgentScope(provided, ctx).usageChoice).toBeNull();
  });

  it("keeps a picked or preset source across agent and target changes", () => {
    const picked = on("", { usageChoice: { selection: OCGO } });
    expect(changeAgent(picked, "codex", ctx).usageChoice).toEqual({ selection: OCGO });
  });

  it("saves a preset that names its source, so an update clears a saved provider", () => {
    const save = (state: LaunchFormState) => presetSpecFromForm(state, launchCapabilities(state, ctx, null));
    expect(save(on("work"))).toMatchObject({ usage_limit_source: "plugin", usage_provider_id: null, usage_provider_account_key: null });
    expect(save(on("work", { usageChoice: { selection: OCGO } }))).toMatchObject({ usage_limit_source: "usage_provider", usage_provider_id: "ocgo" });
  });

  it("counts a source that differs from the default as an override", () => {
    const overrides = (state: LaunchFormState) => {
      const usage = launchUsage(state, ctx);
      return advancedOverrides({ ...state, envEntries: [], usageSelection: usage.selection, usageDefault: usage.fallback }, launchCapabilities(state, ctx, null));
    };
    expect(overrides(on("work"))).toEqual([]);
    expect(overrides(on("work", { usageChoice: { selection: PLUGIN_SELECTION } }))).toEqual(["usage"]);
  });
});
