"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { replacementQuestion, type AssistantQuestion } from "@waypoint/web-core/assistant";

import { assistantSettingsControls, useSessionSettings } from "@waypoint/web-core/hooks/useSessionSettings";
import { useSwitchBackConfirmation } from "@waypoint/web-core/hooks/useSwitchBackConfirmation";
import { partlyApplied } from "@waypoint/web-core/session/settingsFields";
import type { AssistantSettingsSource, SessionRecord } from "@waypoint/web-core/types";

import { useErrorDialogs } from "@/components/errors/ErrorDialogs";
import { useFormFailure } from "@/components/errors/useFormFailure";
import { SwitchBackDialog } from "@/components/session/SwitchBackDialog";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { LoadFailed } from "@/components/ui/LoadFailed";
import { handleAuthFailure } from "@/lib/auth";
import { useLatestCallback } from "@/lib/useLatestCallback";
import { useShellData } from "@/lib/shell-data";

import { SettingsFields } from "./SettingsFields";
import { SettingsFooter } from "./SettingsFooter";
import styles from "./SessionSettings.module.css";

interface SessionSettingsProps {
  session: SessionRecord;
  // Present only for the Personal Assistant.
  assistant?: AssistantSettingsSource;
  // The session record as each step that went through returned it, and as read for a restart
  // question.
  onApplied: (session: SessionRecord) => void;
  // The editor is finished: cancelled, or applied where it does not stay open.
  onDone: () => void;
  // An apply reloads the form with the applied values and keeps it open.
  stayOpen?: boolean;
  onBusyChange?: (busy: boolean) => void;
  onStagedChange?: (staged: boolean) => void;
  // Places the form's parts: the side pane, or a dialog with its own footer.
  // `submit` is what Apply runs, absent while Apply is disabled.
  layout: (parts: { fields: ReactNode; footer: ReactNode; busy: boolean; submit?: () => void }) => ReactNode;
}

// Reads the session as it is when it opens, so a pane that stays open does not refresh it
// under an edit.
export function SessionSettings({ session, assistant, onApplied, onDone, stayOpen, onBusyChange, onStagedChange, layout }: SessionSettingsProps) {
  const { host, token, catalog } = useShellData();
  const assistantControls = useMemo(() => (assistant ? assistantSettingsControls(assistant) : undefined), [assistant]);
  // The restart question after a switch back that could not be picked in place.
  const restartConfirm = useSwitchBackConfirmation(session, catalog);
  const applyButton = useRef<HTMLButtonElement>(null);
  const { connected } = useErrorDialogs();
  const targetId = session.launch_target_id;
  const applyConnected = useCallback(<T,>(run: () => Promise<T>) => connected(run, { verb: "apply", targetId }), [connected, targetId]);
  const controller = useSessionSettings({
    host,
    token,
    open: true,
    session,
    catalog,
    onApplied,
    onAuthFailure: handleAuthFailure,
    isAssistant: Boolean(assistant),
    assistantControls,
    endedWord: "exited",
    confirmRestart: restartConfirm.ask,
    connected: applyConnected,
  });
  const { loading, loadError, applying, dirty } = controller;
  useEffect(() => {
    onBusyChange?.(applying);
    return () => onBusyChange?.(false);
  }, [applying, onBusyChange]);
  useEffect(() => {
    onStagedChange?.(dirty);
    return () => onStagedChange?.(false);
  }, [dirty, onStagedChange]);

  const fields = loading ? (
    <p className={styles.note}>Loading settings…</p>
  ) : loadError ? (
    <LoadFailed title="Couldn't load the settings" error={loadError} onRetry={() => void controller.reload()} />
  ) : (
    <SettingsFields controller={controller} catalog={catalog} session={session} assistant={assistant} />
  );
  const failure = useFormFailure(`settings:${session.id}`);
  const retry = useLatestCallback(() => {
    if (!controller.applyDisabled) apply();
  });
  async function run() {
    failure.clear();
    const staysOpen = stayOpen && !controller.assistantReplacementStaged;
    const ok = await controller.apply({
      reload: staysOpen,
      // A partial failure offers no Retry: the reload has dropped what was staged.
      onFailure: (error, partial) => failure.say(error, partial ? { title: "Settings partly applied" } : { title: "Settings not applied", retry }),
    });
    if (ok && !staysOpen) onDone();
  }
  // A replacement ends the conversation on screen, so it asks first.
  const [question, setQuestion] = useState<AssistantQuestion | null>(null);
  function apply() {
    if (controller.replacement) setQuestion(replacementQuestion(controller.replacement, { catalog, filesWaiting: Boolean(assistant?.filesWaiting?.()) }));
    else void run();
  }
  // The question answers its own failure.
  const replace = async () => {
    const failed: unknown[] = [];
    const ok = await controller.apply({ reload: false, onFailure: (error, partial) => failed.push(partial ? partlyApplied(error) : error) });
    if (failed.length) throw failed[0];
    if (ok) onDone();
  };
  return (
    <>
      {layout({
        fields,
        footer: <SettingsFooter controller={controller} onDone={onDone} onApply={apply} applyRef={applyButton} />,
        busy: applying,
        submit: controller.applyDisabled ? undefined : apply,
      })}
      <SwitchBackDialog question={restartConfirm.question} onAnswer={restartConfirm.answer} opener={applyButton} busy={applying} />
      {question ? <ConfirmDialog open {...question} onConfirm={replace} onClose={() => setQuestion(null)} returnFocus={applyButton} /> : null}
    </>
  );
}
