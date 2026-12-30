import type { SessionSettingsController } from "../hooks/useSessionSettings";
import { findModelOption } from "../launch/models";
import type { AccountProfile, BackendPermissionMode, SessionRecord } from "../types";

type GateController = Pick<
  SessionSettingsController,
  | "caps"
  | "launchSettings"
  | "transportOptions"
  | "transport"
  | "transportChanged"
  | "models"
  | "effortLevels"
  | "model"
  | "effort"
  | "usageProviderOptions"
  | "usageSelection"
  | "launchFieldsAvailable"
  | "launchFieldsDisabledReason"
>;

export interface SettingsFieldGateState extends GateController {
  // The session as the controller last loaded it.
  session: Pick<SessionRecord, "transport"> | null;
}

export interface SettingsFieldGateOptions {
  // The transport the session had when the editor opened.
  openedTransport: string;
  permissionModes: readonly BackendPermissionMode[];
  isAssistant: boolean;
  // Set while an assistant replacement is staged, for a form that shows what the new thread takes:
  // a profile of its own agent, and no tuning, which the request does not carry. A new agent starts
  // on its defaults and the same one keeps the thread's.
  replacement?: { profiles: AccountProfile[] } | null;
}

export interface SettingsFieldGates {
  showPermission: boolean;
  showModel: boolean;
  showEffort: boolean;
  showAccountProfile: boolean;
  // Usage limits from: also where the session has no editable launch fields.
  usageSourceVisible: boolean;
  // The launch fields under Advanced; the assistant's are not edited here.
  launchFieldsShown: boolean;
  advancedVisible: boolean;
  effortOptions: string[];
  accountProfiles: AccountProfile[];
}

// Tuning is hidden, not disabled, where its transport cannot apply it, and while an
// interface switch is staged, which cannot ride the same restart, or a replacement.
export function settingsFieldGates(state: SettingsFieldGateState, options: SettingsFieldGateOptions): SettingsFieldGates {
  const {
    caps,
    launchSettings,
    transportOptions,
    transport,
    transportChanged,
    models,
    effortLevels,
    model,
    effort,
    usageProviderOptions,
    usageSelection,
    launchFieldsAvailable,
    launchFieldsDisabledReason,
    session,
  } = state;
  const { openedTransport, permissionModes, isAssistant, replacement } = options;

  const selectedModel = findModelOption(models, model);
  const effortOptions = selectedModel
    ? // null/undefined efforts mean unknown: offer the agent's full vocabulary.
      selectedModel.supported_efforts == null
      ? effortLevels
      : selectedModel.supported_efforts
    : Array.from(new Set(models.flatMap((option) => option.supported_efforts ?? [])));
  const accountProfiles = replacement?.profiles ?? launchSettings?.account_profiles ?? [];
  const tunable = !transportChanged && !replacement;
  // The option for the interface the session has or will have; it drives the restart-scoped gates.
  const activeTransportOption = transportOptions.find((option) => option.id === (transport ?? session?.transport ?? openedTransport));

  const showPermission =
    tunable &&
    Boolean(caps?.supports_set_permission_mode_inline || caps?.supports_set_permission_mode_with_restart) &&
    permissionModes.length > 0;
  const showModel =
    tunable &&
    Boolean(caps?.supports_set_model_inline || caps?.supports_set_model_with_restart) &&
    (models.length > 0 || model !== null);
  const showEffort =
    tunable &&
    Boolean(caps?.supports_set_effort_inline || caps?.supports_set_effort_with_restart) &&
    (effortOptions.length > 0 || effort !== null);
  const showAccountProfile =
    accountProfiles.length > 0 &&
    // A new thread takes its profile at launch, so no restart support is needed.
    (Boolean(replacement) ||
      Boolean(transportChanged ? activeTransportOption?.supports_account_profile_with_restart : launchSettings?.supports_account_profile_with_restart));
  const usageSourceVisible = usageProviderOptions.length > 0 || usageSelection.source === "usage_provider";
  const launchFieldsShown = !isAssistant;
  const advancedVisible =
    usageSourceVisible ||
    (launchFieldsShown &&
      Boolean(
        launchSettings?.supports_custom_args ||
          launchSettings?.supports_config_overrides ||
          launchFieldsAvailable ||
          launchFieldsDisabledReason !== null,
      ));

  return {
    showPermission,
    showModel,
    showEffort,
    showAccountProfile,
    usageSourceVisible,
    launchFieldsShown,
    advancedVisible,
    effortOptions,
    accountProfiles,
  };
}

// A request that never reaches the server rejects with a TypeError worded by the browser ("Load
// failed" in Safari, "Failed to fetch" in Chrome).
export function settingsErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof TypeError) return "Can't reach the server. Check the connection and try again.";
  return error instanceof Error && error.message ? error.message : fallback;
}

// The apply error to display: none where it repeats the load error already shown, unless an earlier
// step went through.
export function shownApplyError(applyError: string | null, loadError: string | null, partialSuccess: boolean): string | null {
  if (!applyError || (applyError === loadError && !partialSuccess)) return null;
  return `${partialSuccess ? "Some changes were applied before this failed: " : ""}${applyError}`;
}
