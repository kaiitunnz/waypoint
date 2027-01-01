"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  fetchBackendModels,
  fetchLaunchSettings,
  fetchSession,
  fetchUsageProviderOptions,
  setSessionEffort,
  setSessionModel,
  setSessionPermissionMode,
  setSessionTitle,
  setUsageLimitSource,
  updateLaunchSettings,
} from "../api";
import type { BackendCatalog } from "../backends";
import { ConnectCancelled, type Connected, errorSentence } from "../errors";
import {
  confirmAsItStands,
  modelFallback,
  modelRestarts,
  restartQuestion,
  sendSettingsModel,
  settingsSwitchBack,
  type SwitchBackQuestion,
} from "../session/modelFallback";
import type {
  AccountProfile,
  AssistantSettingsSource,
  Backend,
  BackendCapabilities,
  BackendModelOption,
  LaunchSettingsUpdate,
  SessionLaunchSettings,
  SessionRecord,
  SessionTransport,
  TransportSettingsOption,
  UsageProviderOption,
} from "../types";
import {
  assistantReplacement,
  sendReplacement,
  type ReplacementCalls,
  replacementWarning,
  pickModel,
  settingsApplyDisabled,
  settingsChanged,
  stagedUsageSelection,
  usageApplyFields,
  switchesBack,
  transportStaged,
  type ModelPick,
  type SettingsChanged,
  type AssistantReplacement,
} from "../session/settingsChanged";
import { shownApplyError } from "../session/settingsFields";
import { isTurnInFlight } from "../session/tuning";
import type { UsageLimitSourceValue } from "../usageLimitSource";

// Editing model for an existing (redacted) env key. Its stored value is never
// fetched or prefilled: the user may keep it, replace it (typing a new value),
// or remove it.
export type EnvKeyOp = "keep" | "replace" | "remove";

export interface ExistingEnvEntry {
  key: string;
  op: EnvKeyOp;
  // Only meaningful when op === "replace"; empty otherwise. Never a stored value.
  value: string;
}

export interface NewEnvEntry {
  id: number;
  key: string;
  value: string;
}

export type SettingsPlanKind =
  | "none"
  | "inline"
  | "restart-resume"
  | "assistant-replace";

export interface SettingsPlan {
  kind: SettingsPlanKind;
  // How many process restarts the plan will cause across the batched launch
  // PATCH and any separately-applied tuning changes.
  restartCount: number;
  willInterruptTurn: boolean;
  warnings: string[];
}

// Assistant lifecycle actions the editor delegates to the existing controls.
// Agent/interface change and native-thread adoption create a fresh assistant
// (the reset/attach lifecycle); the modal stages the target and the controller
// dispatches it here.
export interface AssistantSettingsControls extends ReplacementCalls {
  accountProfilesFor: (backend: Backend) => AccountProfile[];
}

export function assistantSettingsControls(
  source: Pick<AssistantSettingsSource, "accountProfilesFor" | "onSwitchBackend" | "onAttachThread">,
): AssistantSettingsControls {
  return {
    accountProfilesFor: source.accountProfilesFor,
    onSwitchBackend: async (backend, transport, accountProfileId, usage) => {
      await source.onSwitchBackend(backend, transport as SessionTransport, accountProfileId, usage);
    },
    onAttachThread: async (backend, threadId, accountProfileId, usage) => {
      await source.onAttachThread(backend, threadId, accountProfileId, usage);
    },
  };
}

export interface UseSessionSettingsParams {
  host: string;
  token: string;
  open: boolean;
  session: SessionRecord | null;
  catalog?: BackendCatalog;
  // Where given, applying asks for the host's password when it needs one.
  connected?: Connected;
  onApplied?: (session: SessionRecord) => void;
  onAuthFailure?: () => void;
  // Present only for the Personal Assistant; enables the replacement path.
  isAssistant?: boolean;
  assistantControls?: AssistantSettingsControls;
  // The app's word for a session that has ended, in the replacement's warning.
  endedWord?: "stopped" | "exited";
  // Asks the person the restart question when a switch back turns out to need a restart. Without
  // one, it is not restarted. Must be stable.
  confirmRestart?: (question: SwitchBackQuestion) => boolean | Promise<boolean>;
}

export interface SessionSettingsController {
  loading: boolean;
  loadError: string | null;
  applying: boolean;
  // The apply error as the form shows it, with a prefix after a partial success: none where
  // `loadError` says the same, unless an earlier step went through.
  applyFailure: string | null;

  session: SessionRecord | null;
  launchSettings: SessionLaunchSettings | null;
  caps: BackendCapabilities | undefined;
  models: BackendModelOption[];
  effortLevels: string[];
  defaultModelLabel: string | null;

  // Draft state.
  title: string;
  permissionMode: string | null;
  model: string | null;
  effort: string | null;
  accountProfileId: string | null;
  usageSelection: UsageLimitSourceValue;
  usageProviderOptions: UsageProviderOption[];
  argsText: string;
  configOverridesText: string;
  existingEnv: ExistingEnvEntry[];
  newEnv: NewEnvEntry[];
  // Non-assistant staged interface (transport) for an in-place switch.
  transport: string | null;
  // Assistant-only staged replacement target (agent / interface / thread).
  assistantBackend: Backend | null;
  assistantTransport: string | null;
  assistantThreadId: string | null;
  assistantReplacementStaged: boolean;
  // What Apply starts while a replacement is staged.
  replacement: AssistantReplacement | null;

  // Derived gates.
  dirty: boolean;
  changed: SettingsChanged;
  plan: SettingsPlan;
  applyDisabled: boolean;
  launchFieldsAvailable: boolean;
  launchFieldsDisabledReason: string | null;
  // Interfaces this session may switch to (empty when switching isn't offered).
  transportOptions: TransportSettingsOption[];
  transportSwitchAvailable: boolean;
  transportChanged: boolean;
  // Keys hidden from raw env editing for the *staged* profile.
  hiddenEnvKeys: string[];

  // Draft mutators.
  setTitle: (value: string) => void;
  setPermissionMode: (value: string | null) => void;
  setModel: (value: string | null) => void;
  setEffort: (value: string | null) => void;
  setAccountProfileId: (value: string | null) => void;
  setUsageSelection: (value: UsageLimitSourceValue) => void;
  setArgsText: (value: string) => void;
  setConfigOverridesText: (value: string) => void;
  setExistingEnvOp: (key: string, op: EnvKeyOp) => void;
  setExistingEnvValue: (key: string, value: string) => void;
  // Replaces every existing key's edit at once.
  setExistingEnv: (entries: ExistingEnvEntry[]) => void;
  setNewEnv: (entries: NewEnvEntry[]) => void;
  setTransport: (value: string) => void;
  setAssistantBackend: (backend: Backend) => void;
  setAssistantTransport: (transport: string) => void;
  setAssistantThreadId: (threadId: string | null) => void;

  reload: () => void;
  // With `reload`, the session's values are read again before the apply settles, so `applying` covers the reload.
  // `onFailure` takes a failed apply in place of `applyFailure`; `partial` where an earlier step went
  // through. The staged changes then stay unless something did.
  apply: (options?: { reload?: boolean; onFailure?: (error: unknown, partial: boolean) => void }) => Promise<boolean>;
}

// A TypeError reads as a lost connection, so one raised by this code would hide behind it.
function failureMessage(error: unknown, fallback: string): string {
  if (error instanceof TypeError) console.error(error);
  return errorSentence(error, fallback);
}

function argsToText(args: string[]): string {
  return args.join("\n");
}

function textToArgs(text: string): string[] {
  return text
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
}

export function useSessionSettings(
  params: UseSessionSettingsParams,
): SessionSettingsController {
  const {
    host,
    token,
    open,
    session: candidate,
    catalog,
    onApplied,
    connected = (run) => run(),
    onAuthFailure,
    isAssistant,
    assistantControls,
    confirmRestart,
    endedWord = "stopped",
  } = params;

  const [loading, setLoading] = useState(false);
  // The latest load succeeded, so the draft holds the session's own values.
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [applying, setApplying] = useState(false);
  const [applyError, setApplyError] = useState<string | null>(null);
  const [partialSuccess, setPartialSuccess] = useState(false);

  const [session, setSession] = useState<SessionRecord | null>(candidate);
  const [launchSettings, setLaunchSettings] =
    useState<SessionLaunchSettings | null>(null);
  const [models, setModels] = useState<BackendModelOption[]>([]);
  const [effortLevels, setEffortLevels] = useState<string[]>([]);
  const [defaultModelLabel, setDefaultModelLabel] = useState<string | null>(
    null,
  );

  // Draft.
  const [title, setTitle] = useState("");
  const [permissionMode, setPermissionMode] = useState<string | null>(null);
  const [modelPick, setModelPick] = useState<ModelPick>({ model: null, repicked: false });
  const { model } = modelPick;
  const [effort, setEffort] = useState<string | null>(null);
  const [accountProfileId, setAccountProfileId] = useState<string | null>(null);
  // The source picked in the field; without one it follows the session and a staged profile.
  const [usagePick, setUsagePick] = useState<UsageLimitSourceValue | null>(null);
  const [usageProviderOptions, setUsageProviderOptions] = useState<
    UsageProviderOption[]
  >([]);
  const [argsText, setArgsText] = useState("");
  const [configOverridesText, setConfigOverridesText] = useState("");
  const [existingEnv, setExistingEnv] = useState<ExistingEnvEntry[]>([]);
  const [newEnv, setNewEnv] = useState<NewEnvEntry[]>([]);
  const [transportState, setTransportState] = useState<string | null>(null);
  const [assistantBackend, setAssistantBackendState] = useState<Backend | null>(
    null,
  );
  const [assistantTransport, setAssistantTransportState] = useState<
    string | null
  >(null);
  const [assistantThreadId, setAssistantThreadIdState] = useState<string | null>(
    null,
  );

  // Guards a late fetch from overwriting a newer load or an in-flight apply.
  const loadToken = useRef(0);
  // The account profile the model list was read for; a quiet reload for the same profile keeps the list.
  const modelsProfile = useRef<string | null | undefined>(undefined);

  const sessionId = candidate?.id ?? null;
  const backend = candidate?.backend;
  const transport = candidate?.transport;
  const launchTargetId = candidate?.launch_target_id ?? null;

  // Non-assistant sessions gate every field on the *staged* interface so a
  // pending switch immediately reflects the target pair's capabilities; the
  // assistant keeps its own (current) pair — its interface change is a
  // replacement, handled separately.
  const effectiveTransport =
    !isAssistant && transportState ? transportState : transport;
  const caps = useMemo(() => {
    if (!catalog || !backend || !effectiveTransport) return undefined;
    return catalog.capsFor(backend, effectiveTransport);
  }, [catalog, backend, effectiveTransport]);

  const resetDraft = useCallback(
    (record: SessionRecord, settings: SessionLaunchSettings | null) => {
      setTitle(record.title ?? "");
      setPermissionMode(record.permission_mode ?? null);
      setModelPick({ model: record.model ?? null, repicked: false });
      setEffort(record.effort ?? null);
      setAccountProfileId(record.account_profile_id ?? null);
      setUsagePick(null);
      setArgsText(argsToText(settings?.args ?? record.args ?? []));
      setConfigOverridesText(
        argsToText(settings?.config_overrides ?? record.config_overrides ?? []),
      );
      const protectedKeys = new Set(settings?.protected_launch_env_keys ?? []);
      setExistingEnv(
        (settings?.launch_env_keys ?? [])
          .filter((key) => !protectedKeys.has(key))
          .map((key) => ({ key, op: "keep" as EnvKeyOp, value: "" })),
      );
      setNewEnv([]);
      setTransportState(record.transport);
      setAssistantBackendState(record.backend);
      setAssistantTransportState(record.transport);
      setAssistantThreadIdState(null);
    },
    [],
  );

  const load = useCallback(
    async (opts?: { keepMessages?: boolean; quiet?: boolean }) => {
    if (!sessionId || !backend) return;
    const currentToken = ++loadToken.current;
    setLoading(!opts?.quiet);
    setLoadError(null);
    // A post-failure refresh keeps the apply error/partial-success banner
    // visible; a normal (re)open clears it.
    if (!opts?.keepMessages) {
      setApplyError(null);
      setPartialSuccess(false);
    }
    try {
      const [record, settings, providerOptions] = await Promise.all([
        fetchSession(host, token, sessionId),
        fetchLaunchSettings(host, token, sessionId).catch(() => null),
        // Fetch current provider options fresh on open so a provider refresh
        // since page bootstrap is reflected; best-effort (empty on failure).
        fetchUsageProviderOptions(host, token).catch(() => []),
      ]);
      const profile = record.account_profile_id ?? null;
      const keepModels = opts?.quiet && modelsProfile.current === profile;
      // Model discovery is best-effort; the picker degrades to the current value when it
      // fails (e.g. a backend with no live model list). `undefined` keeps the list as it is.
      const discovery = keepModels
        ? undefined
        : await fetchBackendModels(host, token, backend, {
            launchTargetId,
            accountProfileId: profile,
          }).catch(() => null);
      if (currentToken !== loadToken.current) return;
      setSession(record);
      setLaunchSettings(settings);
      setUsageProviderOptions(providerOptions);
      if (discovery !== undefined) {
        setModels(discovery?.models ?? []);
        setEffortLevels(discovery?.effort_levels ?? []);
        setDefaultModelLabel(discovery?.default_model_label ?? null);
        modelsProfile.current = discovery ? profile : undefined;
      }
      resetDraft(record, settings);
      setLoaded(true);
    } catch (error) {
      if (currentToken !== loadToken.current) return;
      setLoaded(false);
      setLoadError(failureMessage(error, "failed to load settings"));
      if (error instanceof Error && error.message.toLowerCase().includes("auth")) {
        onAuthFailure?.();
      }
    } finally {
      if (currentToken === loadToken.current) setLoading(false);
    }
    },
    [host, token, sessionId, backend, launchTargetId, resetDraft, onAuthFailure],
  );

  useEffect(() => {
    if (open) {
      void load();
    } else {
      // Discard staged (possibly secret) state the moment the editor closes.
      loadToken.current += 1;
      setLoaded(false);
      modelsProfile.current = undefined;
      setLaunchSettings(null);
      setModels([]);
      setEffortLevels([]);
      setExistingEnv([]);
      setNewEnv([]);
      setArgsText("");
      setConfigOverridesText("");
      setApplyError(null);
      setLoadError(null);
      setPartialSuccess(false);
    }
  }, [open, load]);

  // The live record: a switch the agent makes while the editor is open shows at once.
  const fallbackModel = candidate?.fallback_model ?? null;
  const setModel = useCallback((value: string | null) => setModelPick(pickModel(value, fallbackModel)), [fallbackModel]);

  // ── env editing mutators ──────────────────────────────────────────────────
  const setExistingEnvOp = useCallback((key: string, op: EnvKeyOp) => {
    setExistingEnv((prev) =>
      prev.map((entry) =>
        entry.key === key
          ? { ...entry, op, value: op === "replace" ? entry.value : "" }
          : entry,
      ),
    );
  }, []);

  const setExistingEnvValue = useCallback((key: string, value: string) => {
    setExistingEnv((prev) =>
      prev.map((entry) =>
        entry.key === key ? { ...entry, value, op: "replace" } : entry,
      ),
    );
  }, []);

  const setTransport = useCallback((value: string) => {
    setTransportState(value);
  }, []);

  const setAssistantBackend = useCallback(
    (value: Backend) => {
      if (value === (assistantBackend ?? session?.backend)) return;
      setAssistantBackendState(value);
      // Switching agent invalidates a staged interface, thread and account from the old agent.
      setAssistantTransportState(null);
      setAssistantThreadIdState(null);
      setAccountProfileId(value === session?.backend ? (session.account_profile_id ?? null) : null);
    },
    [session, assistantBackend],
  );
  const pickAccountProfile = useCallback(
    (value: string | null) => {
      if (value === accountProfileId) return;
      setAccountProfileId(value);
      // A thread is listed for one account.
      setAssistantThreadIdState(null);
    },
    [accountProfileId],
  );
  const setAssistantTransport = useCallback((value: string) => {
    setAssistantTransportState(value);
  }, []);
  const setAssistantThreadId = useCallback((value: string | null) => {
    setAssistantThreadIdState(value);
  }, []);

  // ── transport switch (non-assistant in-place interface change) ─────────────
  const transportOptions = launchSettings?.transport_options ?? [];
  const transportSwitchAvailable = Boolean(
    !isAssistant &&
      launchSettings?.supports_transport_switch_with_restart &&
      transportOptions.length > 1,
  );
  const transportChanged = transportStaged(session, {
    loaded,
    transport: transportState,
    transportSwitchAvailable,
  });
  // While a switch is staged, advanced fields follow the *target* pair's
  // restart-scoped capability; otherwise the response's own flag.
  const selectedTransportOption = transportOptions.find(
    (option) => option.id === (transportState ?? session?.transport),
  );

  // ── availability / capability gating ──────────────────────────────────────
  const launchFieldsAvailable = transportChanged
    ? Boolean(selectedTransportOption?.supports_launch_settings_with_restart)
    : Boolean(launchSettings?.supports_launch_settings_with_restart);
  const assistantReplacementStaged = Boolean(
    loaded &&
      isAssistant &&
      session &&
      ((assistantBackend !== null && assistantBackend !== session.backend) ||
        (assistantTransport !== null &&
          assistantTransport !== session.transport) ||
        (assistantThreadId !== null && assistantThreadId.length > 0)),
  );
  const launchFieldsDisabledReason = useMemo(() => {
    if (launchFieldsAvailable || !launchSettings) return null;
    if (session?.source === "attached_tmux") {
      return "Waypoint doesn't own this attached tmux process, so its launch settings can't be edited.";
    }
    return `${backend ?? "This backend"} doesn't support restart-applied launch settings.`;
  }, [
    launchFieldsAvailable,
    launchSettings,
    session,
    backend,
  ]);

  // The config-dir key is owned by whichever profile is *staged*; hide it from
  // raw env editing while a profile is selected.
  const hiddenEnvKeys = useMemo(() => {
    const key = launchSettings?.config_dir_env_var;
    return key && accountProfileId ? [key] : [];
  }, [launchSettings?.config_dir_env_var, accountProfileId]);

  // ── env patch computation (redaction-safe) ────────────────────────────────
  const envPatch = useMemo(() => {
    const envSet: Record<string, string> = {};
    const envUnset: string[] = [];
    const hidden = new Set(hiddenEnvKeys);
    for (const entry of existingEnv) {
      if (hidden.has(entry.key)) continue;
      if (entry.op === "replace") {
        // Only emit a value the user actually typed — never synthesize an
        // empty value for an unchanged redacted key. A blank Replace is treated
        // as "keep" so it can't silently wipe a stored secret to "".
        if (entry.value !== "") envSet[entry.key] = entry.value;
      } else if (entry.op === "remove") {
        envUnset.push(entry.key);
      }
    }
    for (const entry of newEnv) {
      const key = entry.key.trim();
      if (!key || hidden.has(key)) continue;
      envSet[key] = entry.value;
    }
    return { envSet, envUnset };
  }, [existingEnv, newEnv, hiddenEnvKeys]);

  const replacement = useMemo(
    () =>
      assistantReplacementStaged && session
        ? assistantReplacement(session, { backend: assistantBackend, transport: assistantTransport, threadId: assistantThreadId, accountProfileId }, catalog)
        : null,
    [assistantReplacementStaged, session, assistantBackend, assistantTransport, assistantThreadId, accountProfileId, catalog],
  );
  // The replacement's agent may not be the one whose launch settings are loaded.
  const usageSelection = stagedUsageSelection(
    session,
    usagePick,
    { accountProfileId, replacement },
    (replacement && replacement.backend !== session?.backend
      ? assistantControls?.accountProfilesFor(replacement.backend)
      : launchSettings?.account_profiles) ?? [],
    usageProviderOptions,
  );

  // ── change detection ──────────────────────────────────────────────────────
  const stagedArgs = useMemo(() => textToArgs(argsText), [argsText]);
  const stagedConfig = useMemo(
    () => textToArgs(configOverridesText),
    [configOverridesText],
  );

  // The model was picked while the agent runs another.
  const repicked = switchesBack(modelPick, fallbackModel);
  const changed = settingsChanged(session, launchSettings, {
    loaded,
    title,
    transport: transportState,
    transportSwitchAvailable,
    permissionMode,
    model,
    switchBack: repicked,
    effort,
    accountProfileId,
    usageSelection,
    args: stagedArgs,
    config: stagedConfig,
    env: Object.keys(envPatch.envSet).length > 0 || envPatch.envUnset.length > 0,
  });
  const {
    title: titleChanged,
    profile: profileChanged,
    permission: permissionChanged,
    model: modelChanged,
    effort: effortChanged,
    usage: usageLimitSourceChanged,
    args: argsChanged,
    config: configChanged,
    env: envChanged,
  } = changed;

  const launchChanged =
    launchFieldsAvailable &&
    !assistantReplacementStaged &&
    (profileChanged || argsChanged || configChanged || envChanged);

  // Any change carried by the single launch-settings PATCH (interface switch
  // plus batched restart-scoped edits).
  const restartLaunchChanged = launchChanged || transportChanged;

  // The live record: whether a turn runs as the change is applied.
  const live = candidate ?? session;
  const switchBack = catalog
    ? settingsSwitchBack(live, catalog, {
        switchBack: repicked,
        model,
        restarting:
          restartLaunchChanged ||
          (permissionChanged && Boolean(caps?.supports_set_permission_mode_with_restart)) ||
          (effortChanged && Boolean(caps?.supports_set_effort_with_restart)),
      })
    : "none";

  const chosenLabel = (catalog && modelFallback(live, catalog, models)?.chosenLabel) || model || "";

  const dirty =
    titleChanged ||
    permissionChanged ||
    modelChanged ||
    effortChanged ||
    usageLimitSourceChanged ||
    restartLaunchChanged ||
    assistantReplacementStaged;

  // ── change plan ───────────────────────────────────────────────────────────
  const plan = useMemo<SettingsPlan>(() => {
    const warnings: string[] = [];
    if (assistantReplacementStaged) {
      warnings.push(replacementWarning(endedWord));
      return {
        kind: "assistant-replace",
        restartCount: 0,
        willInterruptTurn: false,
        warnings,
      };
    }

    const interrupts = Boolean(caps?.settings_change_interrupts_turn);
    let tuneRestarts = 0;
    if (interrupts) {
      tuneRestarts =
        (modelRestarts(modelChanged, switchBack) ? 1 : 0) +
        (effortChanged ? 1 : 0) +
        (permissionChanged ? 1 : 0);
    } else {
      if (
        effortChanged &&
        caps?.supports_set_effort_with_restart &&
        !caps?.supports_set_effort_inline
      ) {
        tuneRestarts += 1;
      }
    }
    const restartCount = (restartLaunchChanged ? 1 : 0) + tuneRestarts;
    const willInterruptTurn = restartCount > 0 && Boolean(live && isTurnInFlight(live));
    const question =
      switchBack === "restart" && restartCount === 1 && live && catalog
        ? restartQuestion(live, catalog, chosenLabel).detail
        : null;

    if (question) {
      warnings.push(question);
    } else {
      if (transportChanged) {
        warnings.push("The session will be restarted, keeping its conversation.");
      } else if (restartCount > 1) {
        warnings.push(
          `Applying these changes will restart the session ${restartCount} times and resume it.`,
        );
      } else if (restartCount === 1) {
        warnings.push("The session process will restart and resume.");
      }
      if (willInterruptTurn) {
        warnings.push("The current turn will be interrupted.");
      }
    }
    if (profileChanged) {
      warnings.push(
        "Switching account profile restarts the session under the new profile. For Codex, a thread with no persisted transcript starts fresh.",
      );
      // The field sits under Advanced, so a change nobody picked is said here.
      if (usageLimitSourceChanged && !usagePick) warnings.push("The usage limit source follows the new profile.");
    }

    let kind: SettingsPlanKind = "none";
    if (restartCount > 0) kind = "restart-resume";
    else if (dirty) kind = "inline";
    return { kind, restartCount, willInterruptTurn, warnings };
  }, [
    assistantReplacementStaged,
    caps,
    modelChanged,
    effortChanged,
    permissionChanged,
    restartLaunchChanged,
    transportChanged,
    profileChanged,
    live,
    switchBack,
    catalog,
    chosenLabel,
    dirty,
    usageLimitSourceChanged,
    usagePick,
    endedWord,
  ]);

  const applyDisabled = settingsApplyDisabled({ loaded, loading, applying, dirty });
  const applyFailure = shownApplyError(applyError, loadError, partialSuccess);

  // ── apply ─────────────────────────────────────────────────────────────────
  const apply = useCallback(async (options?: { reload?: boolean; onFailure?: (error: unknown, partial: boolean) => void }): Promise<boolean> => {
    if (!session || !sessionId) return false;
    setApplying(true);
    setApplyError(null);
    setPartialSuccess(false);
    // Freeze the load token so a stray refresh mid-apply can't clobber results.
    const applyToken = ++loadToken.current;
    let anySucceeded = false;
    const usage = usageApplyFields(usagePick, usageSelection, {
      replacement: assistantReplacementStaged,
      profileChanged,
      usageChanged: usageLimitSourceChanged,
    });
    try {
      // 1. Title first — a title failure stops before any process-changing work.
      if (titleChanged) {
        const updated = await setSessionTitle(
          host,
          token,
          sessionId,
          title.trim(),
        );
        anySucceeded = true;
        setSession(updated);
        onApplied?.(updated);
      }

      // 2. Assistant replacement takes the place of the launch/tune steps: a
      //    native-thread adoption when a thread is staged, otherwise an
      //    agent/interface switch. Both create a fresh assistant and remount.
      if (replacement) {
        if (!assistantControls) {
          throw new Error("assistant controls unavailable");
        }
        await connected(() => sendReplacement(assistantControls, replacement, usage.carried));
        return true;
      }

      // 3. The interface switch and all restart-scoped launch changes in one
      //    PATCH.
      if (restartLaunchChanged) {
        const update: LaunchSettingsUpdate = { restart: true, ...usage.carried };
        if (transportChanged && transportState) update.transport = transportState;
        if (profileChanged) update.account_profile_id = accountProfileId;
        if (argsChanged) update.args = stagedArgs;
        if (configChanged) update.config_overrides = stagedConfig;
        if (Object.keys(envPatch.envSet).length > 0) {
          update.env_set = envPatch.envSet;
        }
        if (envPatch.envUnset.length > 0) update.env_unset = envPatch.envUnset;
        const updated = await connected(() =>
          updateLaunchSettings(host, token, sessionId, update),
        );
        anySucceeded = true;
        setSession(updated);
        onApplied?.(updated);
      }

      // 4. Remaining inline tuning via their own endpoints: permission → model
      //    → effort. Refresh after each.
      if (permissionChanged && permissionMode !== null) {
        const updated = await setSessionPermissionMode(
          host,
          token,
          sessionId,
          permissionMode,
        );
        anySucceeded = true;
        setSession(updated);
        onApplied?.(updated);
      }
      // A switch back the person declines to restart for stays staged.
      let declined = false;
      if (modelChanged) {
        const sent = await sendSettingsModel(
          switchBack,
          (options) => setSessionModel(host, token, sessionId, model, options),
          confirmRestart &&
            catalog &&
            confirmAsItStands(
              () => fetchSession(host, token, sessionId),
              (record) => onApplied?.(record),
              live ?? session,
              (current) => confirmRestart(restartQuestion(current, catalog, chosenLabel)),
            ),
        );
        declined = sent.declined;
        if (sent.updated) {
          anySucceeded = true;
          setSession(sent.updated);
          onApplied?.(sent.updated);
        }
      }
      if (effortChanged) {
        const updated = await setSessionEffort(host, token, sessionId, effort);
        anySucceeded = true;
        setSession(updated);
        onApplied?.(updated);
      }
      // Usage-limit-source via its own non-restart endpoint. Kept last so an
      // earlier failure never leaves a source switch as the only applied change
      // without the user's other edits.
      if (usage.separate) {
        const updated = await setUsageLimitSource(host, token, sessionId, usage.separate);
        anySucceeded = true;
        setSession(updated);
        onApplied?.(updated);
      }
      if (declined) return false;
      if (options?.reload) await load({ quiet: true });
      return true;
    } catch (error) {
      // Backed out of connecting: what was staged stays, with nothing said.
      if (error instanceof ConnectCancelled) return false;
      const message = failureMessage(error, "failed to apply settings");
      if (!options?.onFailure) setApplyError(message);
      // A later independent op failed after an earlier one succeeded: surface a
      // truthful partial-success state and refresh, never roll back. The refresh
      // must keep the error banner (load() otherwise clears it synchronously).
      setPartialSuccess(anySucceeded);
      if (error instanceof Error && error.message.toLowerCase().includes("auth")) {
        onAuthFailure?.();
      }
      if (applyToken === loadToken.current && (anySucceeded || !options?.onFailure)) void load({ keepMessages: true });
      options?.onFailure?.(error, anySucceeded);
      return false;
    } finally {
      setApplying(false);
    }
  }, [
    session,
    sessionId,
    host,
    token,
    titleChanged,
    title,
    assistantReplacementStaged,
    replacement,
    assistantControls,
    accountProfileId,
    restartLaunchChanged,
    transportChanged,
    transportState,
    profileChanged,
    argsChanged,
    stagedArgs,
    configChanged,
    stagedConfig,
    envPatch,
    permissionChanged,
    permissionMode,
    modelChanged,
    model,
    switchBack,
    confirmRestart,
    catalog,
    chosenLabel,
    live,
    effortChanged,
    effort,
    usageLimitSourceChanged,
    usagePick,
    usageSelection,
    onApplied,
    onAuthFailure,
    load,
    connected,
  ]);

  return {
    loading,
    loadError,
    applying,
    applyFailure,
    session,
    launchSettings,
    caps,
    models,
    effortLevels,
    defaultModelLabel,
    title,
    permissionMode,
    model,
    effort,
    accountProfileId,
    usageSelection,
    usageProviderOptions,
    argsText,
    configOverridesText,
    existingEnv,
    newEnv,
    transport: transportState,
    assistantBackend,
    assistantTransport,
    assistantThreadId,
    assistantReplacementStaged,
    replacement,
    dirty,
    changed,
    plan,
    applyDisabled,
    launchFieldsAvailable,
    launchFieldsDisabledReason,
    transportOptions,
    transportSwitchAvailable,
    transportChanged,
    hiddenEnvKeys,
    setTitle,
    setPermissionMode,
    setModel,
    setEffort,
    setAccountProfileId: pickAccountProfile,
    setUsageSelection: setUsagePick,
    setArgsText,
    setConfigOverridesText,
    setExistingEnvOp,
    setExistingEnvValue,
    setExistingEnv,
    setNewEnv,
    setTransport,
    setAssistantBackend,
    setAssistantTransport,
    setAssistantThreadId,
    reload: load,
    apply,
  };
}
