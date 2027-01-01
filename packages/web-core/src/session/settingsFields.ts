import { ApiError, isAuthError } from "../api";
import { errorSentence } from "../errors";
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
  // Set while an assistant replacement is staged: the form lists the new agent's profiles and hides
  // tuning. The request carries none, so a new agent starts on its defaults and the same one keeps the
  // thread's.
  replacementProfiles?: AccountProfile[] | null;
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

// Tuning is hidden, not disabled, where its transport cannot apply it, and while a replacement or an
// interface switch, which cannot ride the same restart, is staged.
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
  const { openedTransport, permissionModes, isAssistant, replacementProfiles } = options;

  const selectedModel = findModelOption(models, model);
  const effortOptions = selectedModel
    ? // null/undefined efforts mean unknown: offer the agent's full vocabulary.
      selectedModel.supported_efforts == null
      ? effortLevels
      : selectedModel.supported_efforts
    : Array.from(new Set(models.flatMap((option) => option.supported_efforts ?? [])));
  const accountProfiles = replacementProfiles ?? launchSettings?.account_profiles ?? [];
  const tunable = !transportChanged && !replacementProfiles;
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
    (Boolean(replacementProfiles) ||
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

// The apply error to display: none where it repeats the load error already shown, unless an earlier
// step went through.
export function shownApplyError(applyError: string | null, loadError: string | null, partialSuccess: boolean): string | null {
  if (!applyError || (applyError === loadError && !partialSuccess)) return null;
  return `${partialSuccess ? "Some changes were applied before this failed: " : ""}${applyError}`;
}

// The failure of an apply some of which went through. The reload has dropped what was staged, so it
// reads as a refusal: nothing is left to try again.
export function partlyApplied(error: unknown): Error {
  if (isAuthError(error)) return error;
  return new ApiError(`Some changes were applied. ${errorSentence(error, "The rest failed")}`, 400);
}
