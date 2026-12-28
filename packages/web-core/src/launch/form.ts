import { agentTransports, defaultTransportFor, permissionModesFor, type BackendCatalog } from "../backends";
import type {
  AccountProfile,
  Backend,
  BackendModelListResponse,
  BackendPermissionMode,
  LaunchEnvInheritance,
  ScheduleCreateRequest,
  SessionCreateRequest,
  SessionPresetSpec,
  SessionTransport,
  UsageProviderOption,
} from "../types";
import {
  PLUGIN_SELECTION,
  profileUsageDefault,
  sameSelection,
  selectionFromRecord,
  type UsageLimitSourceValue,
} from "../usageLimitSource";
import { entriesToRecord, envSummary, inheritedKeys, recordToEntries, type EnvEntry } from "./env";
import { effortLevelsFor } from "./models";
import { sourceSpec, type LaunchSession } from "./sessionSource";

// One launch's fields. cwd and title belong to the launch; the rest can come from a preset.
export interface LaunchFormState {
  backend: Backend;
  transport: SessionTransport;
  accountProfileId: string;
  cwd: string;
  title: string;
  permissionMode: string;
  model: string;
  effort: string;
  customArgsText: string;
  configOverridesText: string;
  envEntries: EnvEntry[];
  // The session whose variables the inherited rows of `envEntries` stand for.
  inheritFrom: string | null;
  // Null leaves the source to the account profile's default.
  usageChoice: UsageChoice | null;
}

// A usage limit source picked for the launch, by the person or from a preset or session.
export interface UsageChoice {
  selection: UsageLimitSourceValue;
  // Set for a source copied from a session: it belongs to that session's agent account, so it holds
  // only on the same account profile ("" for none) and goes when the agent or target changes.
  onProfile?: string;
}

// What the selected host or launch target offers.
export interface LaunchFormContext {
  catalog: BackendCatalog;
  // The agents the host or target can launch, and the one it starts on.
  launchableBackends: Backend[];
  defaultBackend: Backend;
  defaultLaunchEnvByBackend: Record<Backend, Record<string, string>>;
  // Target-merged when a launch target is active.
  accountProfilesByBackend: Record<Backend, AccountProfile[]>;
  usageProviderOptions: UsageProviderOption[];
}

const DEFAULT_PERMISSION_MODE = "default";

export function initialLaunchForm(defaultBackend: Backend, defaultCwd: string, context: LaunchFormContext): LaunchFormState {
  return {
    backend: defaultBackend,
    transport: defaultTransportFor(defaultBackend, context.catalog) ?? "",
    accountProfileId: "",
    cwd: defaultCwd,
    title: "",
    permissionMode: DEFAULT_PERMISSION_MODE,
    model: "",
    effort: "",
    customArgsText: "",
    configOverridesText: "",
    envEntries: recordToEntries(context.defaultLaunchEnvByBackend[defaultBackend]),
    inheritFrom: null,
    usageChoice: null,
  };
}

// The current transport while the agent offers it, else the agent's default.
export function clampTransport(current: SessionTransport, backend: Backend, catalog: BackendCatalog): SessionTransport {
  const transports = agentTransports(backend, catalog);
  if (transports.length === 0 || transports.includes(current)) return current;
  return defaultTransportFor(backend, catalog) ?? transports[0] ?? "";
}

// Clears what belongs to one agent: models, effort levels and profiles do not
// carry over, and the environment returns to the agent's defaults, so variables
// inherited from a session go too.
export function resetAgentScope(state: LaunchFormState, context: LaunchFormContext): LaunchFormState {
  return {
    ...state,
    model: "",
    effort: "",
    accountProfileId: "",
    envEntries: recordToEntries(context.defaultLaunchEnvByBackend[state.backend]),
    inheritFrom: null,
    usageChoice: state.usageChoice?.onProfile === undefined ? state.usageChoice : null,
  };
}

function chosenUsage(state: LaunchFormState): UsageLimitSourceValue | null {
  const choice = state.usageChoice;
  if (!choice || (choice.onProfile !== undefined && choice.onProfile !== state.accountProfileId)) return null;
  return choice.selection;
}

// The source the form shows, and the one it shows with none chosen: the account profile's default,
// which the server applies to a launch that names none.
export function launchUsage(
  state: LaunchFormState,
  context: LaunchFormContext,
): { selection: UsageLimitSourceValue; fallback: UsageLimitSourceValue } {
  const profile = context.accountProfilesByBackend[state.backend]?.find((entry) => entry.id === state.accountProfileId);
  const fallback = profileUsageDefault(profile, context.usageProviderOptions) ?? PLUGIN_SELECTION;
  return { selection: chosenUsage(state) ?? fallback, fallback };
}

export function changeAgent(state: LaunchFormState, backend: Backend, context: LaunchFormContext): LaunchFormState {
  return resetAgentScope(
    { ...state, backend, transport: clampTransport(state.transport, backend, context.catalog) },
    context,
  );
}

// Fills the form from a preset. Presets carry launch defaults only, so cwd and
// title stay as they are.
export function applyPresetSpec(state: LaunchFormState, spec: SessionPresetSpec, context: LaunchFormContext): LaunchFormState {
  const backend = (spec.backend as Backend | null | undefined) ?? state.backend;
  const base = backend === state.backend ? state : changeAgent(state, backend, context);
  return {
    ...base,
    permissionMode: spec.permission_mode || base.permissionMode,
    customArgsText: (spec.args ?? []).join("\n"),
    configOverridesText: (spec.config_overrides ?? []).join("\n"),
    // Every preset the form saves holds the agent's readout, so that one is not a choice.
    usageChoice:
      spec.usage_limit_source === "usage_provider"
        ? {
            selection: {
              source: "usage_provider",
              providerId: spec.usage_provider_id ?? null,
              accountKey: spec.usage_provider_account_key ?? null,
            },
          }
        : null,
    model: spec.model ?? "",
    effort: spec.effort ?? "",
    accountProfileId: spec.account_profile_id ?? "",
    envEntries: recordToEntries(spec.launch_env ?? {}),
    inheritFrom: null,
    transport: spec.transport || base.transport,
  };
}

// Fills the form from an open session as a preset would, except that its variables
// stay on the server: the rows arrive with `withInheritedEnv`. A session without a
// permission mode takes the agent's default, and its usage limit source is copied as
// it is, the agent's readout included.
export function applySessionSource(state: LaunchFormState, session: LaunchSession, context: LaunchFormContext): LaunchFormState {
  const filled = applyPresetSpec(state, sourceSpec(session), context);
  return {
    ...filled,
    permissionMode: session.permission_mode || DEFAULT_PERMISSION_MODE,
    inheritFrom: session.id,
    usageChoice: { selection: selectionFromRecord(session), onProfile: session.account_profile_id ?? "" },
  };
}

// The inherited rows, unless the form has left the session since (another agent or target). Rows the
// person added before they arrived stay, after them, and keep their ids.
export function withInheritedEnv(state: LaunchFormState, sessionId: string, entries: EnvEntry[]): LaunchFormState {
  if (state.inheritFrom !== sessionId) return state;
  const taken = state.envEntries.reduce((max, entry) => Math.max(max, entry.id), 0);
  const inherited = entries.map((entry, index) => ({ ...entry, id: taken + index + 1 }));
  return { ...state, envEntries: [...inherited, ...state.envEntries] };
}

export function effortOptionsFor(modelInfo: BackendModelListResponse | null, model: string): string[] {
  if (!modelInfo) return [];
  return effortLevelsFor(modelInfo.models, modelInfo.effort_levels ?? [], model || null, modelInfo.default_model_id ?? null);
}

export interface LaunchCapabilities {
  transports: SessionTransport[];
  showInterface: boolean;
  accountProfiles: AccountProfile[];
  showAccount: boolean;
  permissionOptions: readonly BackendPermissionMode[];
  showPermission: boolean;
  modelSupported: boolean;
  effortSupported: boolean;
  effortOptions: string[];
  showEffort: boolean;
  supportsCustomArgs: boolean;
  supportsConfigOverrides: boolean;
}

export function launchCapabilities(
  state: LaunchFormState,
  context: LaunchFormContext,
  modelInfo: BackendModelListResponse | null,
): LaunchCapabilities {
  const { catalog } = context;
  const transports = agentTransports(state.backend, catalog);
  const accountProfiles = context.accountProfilesByBackend[state.backend] ?? [];
  const permissionOptions = permissionModesFor(state.backend, catalog);
  const agent = catalog.agentCaps(state.backend);
  // Over a terminal transport a launch carries only what the agent's launch flags pin.
  const terminal = catalog.transportCaps(state.transport)?.is_structured === false;
  const modelSupported = !(terminal && agent?.supports_terminal_launch_model === false);
  const effortSupported = !(terminal && agent?.supports_terminal_launch_effort === false);
  const effortOptions = effortOptionsFor(modelInfo, state.model);
  return {
    transports,
    showInterface: transports.length > 1,
    accountProfiles,
    showAccount: accountProfiles.length > 0,
    permissionOptions,
    showPermission: permissionOptions.length > 0,
    modelSupported,
    effortSupported,
    effortOptions,
    showEffort: effortSupported && effortOptions.length > 0,
    supportsCustomArgs: agent?.supports_custom_cli_args ?? false,
    supportsConfigOverrides: agent?.supports_config_overrides ?? false,
  };
}

// Drops values the current agent, transport or model no longer offers. Returns
// `state` itself when nothing changes.
export function clampLaunchForm(
  state: LaunchFormState,
  context: LaunchFormContext,
  modelInfo: BackendModelListResponse | null,
): LaunchFormState {
  const { launchableBackends, defaultBackend } = context;
  if (launchableBackends.length > 0 && !launchableBackends.includes(state.backend)) {
    const next = launchableBackends.includes(defaultBackend) ? defaultBackend : launchableBackends[0];
    return clampLaunchForm(changeAgent(state, next, context), context, null);
  }
  // An agent the catalog does not describe yet has unknown options: keep its
  // values until the catalog arrives.
  if (!context.catalog.byId(state.backend)) return state;
  const caps = launchCapabilities(state, context, modelInfo);
  const transport = clampTransport(state.transport, state.backend, context.catalog);
  const permissionMode = caps.permissionOptions.some((option) => option.id === state.permissionMode)
    ? state.permissionMode
    : (caps.permissionOptions[0]?.id ?? DEFAULT_PERMISSION_MODE);
  // Wait for the model list: before it loads no level can be told invalid, and a
  // preset's effort must survive until its model arrives.
  const effort = modelInfo && state.effort && !caps.effortOptions.includes(state.effort) ? "" : state.effort;
  const accountProfileId =
    state.accountProfileId && !caps.accountProfiles.some((profile) => profile.id === state.accountProfileId)
      ? ""
      : state.accountProfileId;
  if (
    transport === state.transport &&
    permissionMode === state.permissionMode &&
    effort === state.effort &&
    accountProfileId === state.accountProfileId
  ) {
    return state;
  }
  return { ...state, transport, permissionMode, effort, accountProfileId };
}

const lines = (text: string) =>
  text
    .split("\n")
    .map((value) => value.trim())
    .filter(Boolean);

const usageFields = (selection: UsageLimitSourceValue) => ({
  usage_limit_source: selection.source,
  usage_provider_id: selection.providerId,
  usage_provider_account_key: selection.accountKey,
});

// What a launch pins besides cwd, title and the launch target; a preset saved
// from the form holds exactly these. Variables inherited from a session are left
// out: a preset's values can be read back by the browser. A usage limit source
// nobody chose is left out too, so the server applies the profile's default.
function launchFields(state: LaunchFormState, caps: LaunchCapabilities) {
  const usage = chosenUsage(state);
  return {
    backend: state.backend,
    transport: state.transport || null,
    model: caps.modelSupported ? state.model.trim() || null : null,
    effort: caps.effortSupported ? state.effort.trim() || null : null,
    permission_mode: state.permissionMode || null,
    account_profile_id: state.accountProfileId || null,
    ...(usage ? usageFields(usage) : {}),
    args: caps.supportsCustomArgs ? lines(state.customArgsText) : [],
    config_overrides: caps.supportsConfigOverrides ? lines(state.configOverridesText) : [],
    launch_env: entriesToRecord(state.envEntries),
  };
}

// A preset update keeps what it is not sent, so the source is always named; the agent's readout
// clears a saved provider and pins nothing.
export function presetSpecFromForm(state: LaunchFormState, caps: LaunchCapabilities): SessionPresetSpec {
  return { ...launchFields(state, caps), ...usageFields(chosenUsage(state) ?? PLUGIN_SELECTION) };
}

function inheritance(state: LaunchFormState): { inherit_launch_env?: LaunchEnvInheritance } {
  const keys = inheritedKeys(state.envEntries);
  return state.inheritFrom && keys.length > 0 ? { inherit_launch_env: { session_id: state.inheritFrom, keys } } : {};
}

export function createSessionRequest(
  state: LaunchFormState,
  caps: LaunchCapabilities,
  launchTargetId: string | null,
  presetId: string | null,
): SessionCreateRequest {
  return {
    ...launchFields(state, caps),
    cwd: state.cwd,
    title: state.title || null,
    launch_target_id: launchTargetId || null,
    source_mode: "managed",
    preset_id: presetId,
    ...inheritance(state),
  };
}

// The launch half of `POST /api/schedules`; the timing comes from withScheduleTiming.
export function scheduleLaunchRequest(
  state: LaunchFormState,
  caps: LaunchCapabilities,
  launchTargetId: string | null,
  initialPrompt: string,
  presetId: string | null,
): ScheduleCreateRequest {
  return {
    ...launchFields(state, caps),
    cwd: state.cwd,
    title: state.title.trim() || null,
    launch_target_id: launchTargetId || null,
    // An explicit transport supersedes launch_mode, so the mode stays "auto".
    launch_mode: "auto",
    initial_prompt: initialPrompt.trim() || null,
    preset_id: presetId,
    ...inheritance(state),
  };
}

// The Advanced settings that differ from the defaults, for its collapsed summary.
export function advancedOverrides(
  state: Pick<LaunchFormState, "envEntries" | "customArgsText" | "configOverridesText"> & {
    usageSelection: UsageLimitSourceValue;
    usageDefault: UsageLimitSourceValue;
  },
  caps: LaunchCapabilities,
): string[] {
  const set: string[] = [];
  if (!sameSelection(state.usageSelection, state.usageDefault)) set.push("usage");
  if (envSummary(state.envEntries)) set.push("environment");
  if (caps.supportsCustomArgs && state.customArgsText.trim()) set.push("arguments");
  if (caps.supportsConfigOverrides && state.configOverridesText.trim()) set.push("overrides");
  return set;
}
