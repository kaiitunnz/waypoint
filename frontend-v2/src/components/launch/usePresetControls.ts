"use client";

import { useEffect, useEffectEvent, useRef, useState } from "react";

import { isAuthError } from "@waypoint/web-core/api";
import { humaniseBackend } from "@waypoint/web-core/backends";
import type { LaunchContext } from "@waypoint/web-core/hooks/useLaunchContext";
import type { LaunchForm } from "@waypoint/web-core/hooks/useLaunchForm";
import { inheritedKeys } from "@waypoint/web-core/launch/env";
import { loadPresetSpec, presetBackendUnsupported, presetNeedsFullSpec } from "@waypoint/web-core/launch/presets";
import type { SessionPresetSummary, SessionPresetWriteRequest } from "@waypoint/web-core/types";

import { useToast } from "@/components/ui/Toast";
import { handleAuthFailure } from "@/lib/auth";
import { useFormFailure } from "@/components/errors/useFormFailure";

import type { SessionSourceInput } from "./useLaunchOver";

const SAME_AS_SESSION = "Same as this session";
const INHERITED_NOT_SAVED = "Variables inherited from this session are not saved.";

// What fills the form: a preset (none, when the id is null) or the open session.
type Selection = { kind: "preset"; id: string | null } | { kind: "source" };
const NO_PRESET: Selection = { kind: "preset", id: null };

// The row that fills the form from the open session.
export interface SourceControl {
  label: string;
  sub: string;
  selected: boolean;
  // Launch waits until the session's variables have arrived.
  loading: boolean;
  error: string | null;
  select: () => void;
  retry: () => void;
}

export interface PresetControls {
  // Null where the form does not start from a session, or its session cannot be a source.
  source: SourceControl | null;
  presets: SessionPresetSummary[];
  defaultPresetId: string | null;
  selectedId: string | null;
  selected: SessionPresetSummary | null;
  // Neither a preset nor the session is chosen.
  noPreset: boolean;
  // Said where a preset is saved or updated from a form that holds variables of the session.
  inheritNote: string | null;
  busy: boolean;
  select: (id: string | null) => void;
  // Overwrites a preset's settings with the form's; its name and description stay.
  update: (preset: SessionPresetSummary) => void;
  setDefault: (preset: SessionPresetSummary) => void;
  askDelete: (preset: SessionPresetSummary) => void;
  pendingDelete: SessionPresetSummary | null;
  confirmDelete: () => Promise<void>;
  cancelDelete: () => void;
  saving: boolean;
  openSave: () => void;
  closeSave: () => void;
  save: (payload: SessionPresetWriteRequest) => Promise<void>;
}

export function usePresetControls(
  launch: LaunchContext,
  form: LaunchForm,
  initialId: string | null,
  launchTargetId: string,
  sourceInput: SessionSourceInput | null = null,
): PresetControls {
  const { toast } = useToast();
  // A new object for each choice of the source, which starts its variables over.
  const [selection, setSelection] = useState<Selection>({ kind: "preset", id: initialId });
  // Another target clears the agent's settings, so the form no longer holds the preset.
  const [presetTarget, setPresetTarget] = useState(launchTargetId);
  if (presetTarget !== launchTargetId) {
    setPresetTarget(launchTargetId);
    setSelection(NO_PRESET);
  }
  // Only the latest choice on the current target fills the form; a slower fetch
  // for an earlier one is dropped.
  const latest = useRef(0);
  const currentTarget = useRef(launchTargetId);
  useEffect(() => {
    currentTarget.current = launchTargetId;
  });
  const [busy, setBusy] = useState(false);
  const [pendingDelete, setPendingDelete] = useState<SessionPresetSummary | null>(null);
  const [saving, setSaving] = useState(false);
  const { presets } = launch;
  const sourceSelected = selection.kind === "source";
  // The form can open from an earlier read: a preset deleted since then is not chosen.
  const chosenId =
    selection.kind === "preset" && presets.some((preset) => preset.id === selection.id) ? selection.id : null;
  const inheritNote = inheritedKeys(form.envEntries).length > 0 ? INHERITED_NOT_SAVED : null;

  // The session's variables join the form once they are known, once for each choice of the session: a
  // later read does not undo the person's edits.
  const settings = sourceInput?.settings ?? null;
  const sessionId = sourceInput?.session.id ?? null;
  const { inheritEnv, inheritFrom } = form;
  const filled = useRef<Selection | null>(null);
  useEffect(() => {
    if (selection.kind !== "source" || !sessionId || settings?.status !== "ready" || filled.current === selection) return;
    filled.current = selection;
    inheritEnv(sessionId, settings.entries);
  }, [selection, sessionId, settings?.status, settings?.entries, inheritEnv]);
  // Changing the agent or the target drops the variables: nothing then waits for them.
  const fromSession = sourceSelected && sessionId !== null && inheritFrom === sessionId;

  function fail(error: unknown, fallback: string) {
    if (isAuthError(error)) {
      handleAuthFailure();
      return;
    }
    toast({ message: error instanceof Error ? error.message : fallback, tone: "error" });
  }

  async function apply(id: string, request: number, target: string) {
    const summary = presets.find((preset) => preset.id === id);
    if (!summary) return;
    const current = () => request === latest.current && target === currentTarget.current;
    try {
      const spec = await loadPresetSpec(summary, launch.fetchPreset);
      if (current()) form.applyPreset(spec);
    } catch (error) {
      if (!current()) return;
      // Half-filled, an Update would overwrite the preset's variables with none.
      setSelection(NO_PRESET);
      fail(error, "failed to load preset");
    }
  }

  // A preset with variables opens once their values arrive.
  const applyInitial = useEffectEvent(() => {
    const summary = presets.find((preset) => preset.id === initialId);
    if (summary && presetNeedsFullSpec(summary)) void apply(summary.id, latest.current, launchTargetId);
  });
  useEffect(() => {
    applyInitial();
  }, []);

  // Rejects with the failure, for a dialog that says it itself.
  async function busyWhile(action: () => Promise<void>) {
    setBusy(true);
    try {
      await action();
    } finally {
      setBusy(false);
    }
  }

  const run = (action: () => Promise<void>, fallback: string) => busyWhile(action).catch((error) => fail(error, fallback));
  const saveFailure = useFormFailure("preset-update");

  const source: SourceControl | null = sourceInput
    ? {
        label: SAME_AS_SESSION,
        sub: sourceInput.sub,
        selected: sourceSelected,
        loading: fromSession && sourceInput.settings.status === "loading",
        error: fromSession && sourceInput.settings.status === "error" ? sourceInput.settings.error : null,
        select: () => {
          if (sourceInput.unsupported) {
            toast({
              message: `This session uses ${humaniseBackend(sourceInput.unsupported, launch.catalog)}, which this target can't launch`,
              tone: "error",
            });
            return;
          }
          // A preset still loading must not fill the form over the session.
          latest.current += 1;
          setSelection({ kind: "source" });
          form.applySource(sourceInput.session);
        },
        retry: sourceInput.settings.retry,
      }
    : null;

  return {
    source,
    presets,
    defaultPresetId: launch.defaultPresetId,
    selectedId: chosenId,
    selected: presets.find((preset) => preset.id === chosenId) ?? null,
    noPreset: chosenId === null && !sourceSelected,
    inheritNote,
    busy,
    select: (id) => {
      const summary = presets.find((preset) => preset.id === id);
      const unsupported = presetBackendUnsupported(summary ?? null, launch.defaults.launchableBackends);
      if (summary && unsupported) {
        toast({ message: `${summary.name} uses ${humaniseBackend(unsupported, launch.catalog)}, which this target can't launch`, tone: "error" });
        return;
      }
      const request = ++latest.current;
      setSelection({ kind: "preset", id });
      if (id) void apply(id, request, launchTargetId);
    },
    update: (preset) => {
      saveFailure.clear();
      void busyWhile(async () => {
        await launch.savePreset({ spec: form.presetSpec() }, preset.id);
        toast({ message: `Updated ${preset.name}${inheritNote ? `. ${inheritNote}` : ""}` });
      }).catch((error) => saveFailure.say(error, { title: "Preset not updated" }));
    },
    setDefault: (preset) =>
      void run(async () => {
        await launch.setDefaultPreset(preset.id);
        toast({ message: `${preset.name} is the default` });
      }, "failed to set the default"),
    askDelete: setPendingDelete,
    pendingDelete,
    confirmDelete: async () => {
      const preset = pendingDelete;
      if (!preset) return;
      await busyWhile(async () => {
        await launch.deletePreset(preset.id);
        setSelection((current) => (current.kind === "preset" && current.id === preset.id ? NO_PRESET : current));
        toast({ message: `Deleted ${preset.name}` });
      });
    },
    cancelDelete: () => setPendingDelete(null),
    saving,
    openSave: () => setSaving(true),
    closeSave: () => setSaving(false),
    save: (payload) =>
      busyWhile(async () => {
        const created = await launch.savePreset(payload, null);
        // The form already holds the new preset's settings, so it is selected as is, unless it starts
        // from a session: its inherited variables are not the preset's.
        if (created) setSelection((current) => (current.kind === "source" ? current : { kind: "preset", id: created }));
        setSaving(false);
        toast({ message: `Saved ${payload.name ?? "preset"}` });
      }),
  };
}
