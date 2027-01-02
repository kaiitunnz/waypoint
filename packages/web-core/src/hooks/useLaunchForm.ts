"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { fetchUsageProviderOptions } from "../api";
import type { BackendCatalog } from "../backends";
import type { EnvEntry } from "../launch/env";
import type { LaunchSession } from "../launch/sessionSource";
import {
  applyPresetSpec,
  applySessionSource,
  changeAgent,
  clampLaunchForm,
  createSessionRequest,
  initialLaunchForm,
  launchCapabilities,
  launchUsage,
  presetSpecFromForm,
  resetAgentScope,
  scheduleLaunchRequest,
  withInheritedEnv,
  type LaunchCapabilities,
  type LaunchFormContext,
  type LaunchFormState,
} from "../launch/form";
import type {
  AccountProfile,
  Backend,
  BackendModelListResponse,
  ScheduleCreateRequest,
  SessionCreateRequest,
  SessionPresetSpec,
  SessionTransport,
  UsageProviderOption,
} from "../types";
import type { UsageLimitSourceValue } from "../usageLimitSource";
import { useLaunchModels } from "./useLaunchModels";

export interface UseLaunchFormParams {
  host: string;
  token: string;
  // Must be stable.
  onAuthFailure?: () => void;
  // False skips the form's reads, for a view that does not show it.
  fetchOptions: boolean;
  launchableBackends: Backend[];
  defaultBackend: Backend;
  defaultCwd: string;
  launchTargetId: string | null;
  defaultLaunchEnvByBackend: Record<Backend, Record<string, string>>;
  accountProfilesByBackend: Record<Backend, AccountProfile[]>;
  usageProviderOptions: UsageProviderOption[];
  catalog: BackendCatalog;
  // Fills the form as it opens, for a preset whose spec is at hand.
  initialPreset?: SessionPresetSpec | null;
}

// The launch form behind New and Schedule, over the pure state in launch/form.
export interface LaunchForm {
  caps: LaunchCapabilities;
  backend: Backend;
  cwd: string;
  setCwd: (value: string) => void;
  title: string;
  setTitle: (value: string) => void;
  model: string;
  setModel: (value: string) => void;
  effort: string;
  setEffort: (value: string) => void;
  transport: SessionTransport;
  setTransport: (value: SessionTransport) => void;
  permissionMode: string;
  setPermissionMode: (value: string) => void;
  accountProfileId: string;
  setAccountProfileId: (value: string) => void;
  customArgsText: string;
  setCustomArgsText: (value: string) => void;
  configOverridesText: string;
  setConfigOverridesText: (value: string) => void;
  envEntries: EnvEntry[];
  setEnvEntries: (entries: EnvEntry[]) => void;
  modelInfo: BackendModelListResponse | null;
  usageProviderOptions: UsageProviderOption[];
  // The source shown, and the one shown with none picked: the account profile's default.
  usageSelection: UsageLimitSourceValue;
  usageDefault: UsageLimitSourceValue;
  setUsageSelection: (value: UsageLimitSourceValue) => void;
  changeBackend: (backend: Backend) => void;
  applyPreset: (spec: SessionPresetSpec) => void;
  // Fills the form as an open session has it, as a preset would; its variables follow with `inheritEnv`.
  applySource: (session: LaunchSession) => void;
  // Gives the session's variable rows to the form while it still starts from that session.
  inheritEnv: (sessionId: string, entries: EnvEntry[]) => void;
  // The session the form starts from, until the agent or the target changes.
  inheritFrom: string | null;
  presetSpec: () => SessionPresetSpec;
  createRequest: (presetId: string | null) => SessionCreateRequest;
  scheduleRequest: (initialPrompt: string, presetId: string | null) => ScheduleCreateRequest;
}

export function useLaunchForm({
  host,
  token,
  onAuthFailure,
  fetchOptions,
  launchableBackends,
  defaultBackend,
  defaultCwd,
  launchTargetId,
  defaultLaunchEnvByBackend,
  accountProfilesByBackend,
  usageProviderOptions: bootstrapOptions,
  catalog,
  initialPreset,
}: UseLaunchFormParams): LaunchForm {
  // The options that came with the page can be stale, so read them again on opening and on an account
  // change: the default shown must be the server's.
  const [readOptions, setReadOptions] = useState<{ host: string; options: UsageProviderOption[] } | null>(null);
  const usageProviderOptions = readOptions?.host === host ? readOptions.options : bootstrapOptions;
  const context = useMemo<LaunchFormContext>(
    () => ({
      catalog,
      launchableBackends,
      defaultBackend,
      defaultLaunchEnvByBackend,
      accountProfilesByBackend,
      usageProviderOptions,
    }),
    [catalog, launchableBackends, defaultBackend, defaultLaunchEnvByBackend, accountProfilesByBackend, usageProviderOptions],
  );
  const contextRef = useRef(context);
  useEffect(() => {
    contextRef.current = context;
  });
  const [state, setState] = useState<LaunchFormState>(() => {
    const initial = initialLaunchForm(defaultBackend, defaultCwd, context);
    return initialPreset ? applyPresetSpec(initial, initialPreset, context) : initial;
  });
  const modelInfo = useLaunchModels(
    host,
    token,
    state.backend,
    launchTargetId,
    state.accountProfileId || null,
    onAuthFailure,
    fetchOptions,
  );

  const { accountProfileId } = state;
  useEffect(() => {
    if (!fetchOptions || !host || !token) return;
    let current = true;
    fetchUsageProviderOptions(host, token)
      .then((options) => {
        if (current) setReadOptions({ host, options });
      })
      // The options the page came with stand.
      .catch(() => {});
    return () => {
      current = false;
    };
  }, [host, token, fetchOptions, accountProfileId]);

  const patch = useCallback((next: Partial<LaunchFormState>) => setState((current) => ({ ...current, ...next })), []);

  // A new default agent or default environment restarts the form on it. Each
  // reset compares with the value it last saw, so new objects with the same
  // defaults keep what the person filled in.
  const envKey = JSON.stringify(defaultLaunchEnvByBackend);
  const seen = useRef({ defaultBackend, envKey, launchTargetId, defaultCwd });
  useEffect(() => {
    if (seen.current.defaultBackend === defaultBackend && seen.current.envKey === envKey) return;
    seen.current = { ...seen.current, defaultBackend, envKey };
    setState((current) => changeAgent(current, defaultBackend, contextRef.current));
  }, [defaultBackend, envKey]);

  useEffect(() => {
    if (seen.current.launchTargetId === launchTargetId) return;
    seen.current = { ...seen.current, launchTargetId };
    setState((current) => resetAgentScope(current, contextRef.current));
  }, [launchTargetId]);

  useEffect(() => {
    if (seen.current.defaultCwd === defaultCwd) return;
    seen.current = { ...seen.current, defaultCwd };
    patch({ cwd: defaultCwd });
  }, [defaultCwd, patch]);

  // Keep the form within what the agent, interface and model offer, including
  // when the catalog or the model list arrives late.
  useEffect(() => {
    setState((current) => clampLaunchForm(current, context, modelInfo));
  }, [state, context, modelInfo]);

  const caps = useMemo(() => launchCapabilities(state, context, modelInfo), [state, context, modelInfo]);

  const changeBackend = useCallback((backend: Backend) => {
    setState((current) => changeAgent(current, backend, contextRef.current));
  }, []);

  const applyPreset = useCallback((spec: SessionPresetSpec) => {
    setState((current) => applyPresetSpec(current, spec, contextRef.current));
  }, []);

  const applySource = useCallback((session: LaunchSession) => {
    setState((current) => applySessionSource(current, session, contextRef.current));
  }, []);

  const inheritEnv = useCallback((sessionId: string, entries: EnvEntry[]) => {
    setState((current) => withInheritedEnv(current, sessionId, entries));
  }, []);

  const setCwd = useCallback((cwd: string) => patch({ cwd }), [patch]);
  const setTitle = useCallback((title: string) => patch({ title }), [patch]);
  const setModel = useCallback((model: string) => patch({ model }), [patch]);
  const setEffort = useCallback((effort: string) => patch({ effort }), [patch]);
  const setTransport = useCallback((transport: SessionTransport) => patch({ transport }), [patch]);
  const setPermissionMode = useCallback((permissionMode: string) => patch({ permissionMode }), [patch]);
  const setAccountProfileId = useCallback((accountProfileId: string) => patch({ accountProfileId }), [patch]);
  const setCustomArgsText = useCallback((customArgsText: string) => patch({ customArgsText }), [patch]);
  const setConfigOverridesText = useCallback(
    (configOverridesText: string) => patch({ configOverridesText }),
    [patch],
  );
  const setEnvEntries = useCallback((envEntries: EnvEntry[]) => patch({ envEntries }), [patch]);
  const setUsageSelection = useCallback(
    (selection: UsageLimitSourceValue) => patch({ usageChoice: { selection } }),
    [patch],
  );
  const usage = useMemo(() => launchUsage(state, context), [state, context]);

  const presetSpec = useCallback(() => presetSpecFromForm(state, caps), [state, caps]);
  const createRequest = useCallback(
    (presetId: string | null) => createSessionRequest(state, caps, launchTargetId, presetId),
    [state, caps, launchTargetId],
  );
  const scheduleRequest = useCallback(
    (initialPrompt: string, presetId: string | null) =>
      scheduleLaunchRequest(state, caps, launchTargetId, initialPrompt, presetId),
    [state, caps, launchTargetId],
  );

  return {
    caps,
    backend: state.backend,
    cwd: state.cwd,
    setCwd,
    title: state.title,
    setTitle,
    model: state.model,
    setModel,
    effort: state.effort,
    setEffort,
    transport: state.transport,
    setTransport,
    permissionMode: state.permissionMode,
    setPermissionMode,
    accountProfileId: state.accountProfileId,
    setAccountProfileId,
    customArgsText: state.customArgsText,
    setCustomArgsText,
    configOverridesText: state.configOverridesText,
    setConfigOverridesText,
    envEntries: state.envEntries,
    setEnvEntries,
    modelInfo,
    usageProviderOptions,
    usageSelection: usage.selection,
    usageDefault: usage.usageDefault,
    setUsageSelection,
    changeBackend,
    applyPreset,
    applySource,
    inheritEnv,
    inheritFrom: state.inheritFrom,
    presetSpec,
    createRequest,
    scheduleRequest,
  };
}
