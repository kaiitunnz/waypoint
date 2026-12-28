"use client";

import { useCallback, useEffect, useMemo, type ReactNode } from "react";

import { humaniseBackend } from "@waypoint/web-core/backends";
import { useConfirmation } from "@waypoint/web-core/hooks/useConfirmation";
import { assistantSettingsControls, useSessionSettings } from "@waypoint/web-core/hooks/useSessionSettings";
import { restartQuestion, type SwitchBackQuestion } from "@waypoint/web-core/session/modelFallback";
import type { AssistantSettingsSource, SessionRecord } from "@waypoint/web-core/types";

import { ActionChip } from "@/components/ui/ActionChip";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { handleAuthFailure } from "@/lib/auth";
import { useShellData } from "@/lib/shell-data";

import { SettingsFields } from "./SettingsFields";
import { SettingsFooter } from "./SettingsFooter";
import styles from "./SessionSettings.module.css";

interface SessionSettingsProps {
  session: SessionRecord;
  // Present only for the Personal Assistant.
  assistant?: AssistantSettingsSource;
  // Each step that went through, with the session record it returned.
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
  const restartConfirm = useConfirmation<SwitchBackQuestion>();
  const { ask } = restartConfirm;
  const confirmRestart = useCallback(
    (current: SessionRecord, chosenLabel: string) =>
      ask(restartQuestion(current, humaniseBackend(current.backend, catalog), chosenLabel)),
    [ask, catalog],
  );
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
    confirmRestart,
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
    <div className={styles.failure} role="alert">
      <p>{loadError}</p>
      <ActionChip icon="refresh" onClick={() => void controller.reload()}>
        Retry
      </ActionChip>
    </div>
  ) : (
    <SettingsFields controller={controller} catalog={catalog} session={session} assistant={assistant} />
  );
  const apply = () => {
    const staysOpen = stayOpen && !controller.assistantReplacementStaged;
    void controller.apply({ reload: staysOpen }).then((ok) => {
      if (ok && !staysOpen) onDone();
    });
  };
  const refused = restartConfirm.question;
  return (
    <>
      {layout({
        fields,
        footer: <SettingsFooter controller={controller} onDone={onDone} onApply={apply} />,
        busy: applying,
        submit: controller.applyDisabled ? undefined : apply,
      })}
      <ConfirmDialog
        open={refused !== null}
        title={refused?.title ?? ""}
        detail={refused?.detail ?? ""}
        confirmLabel={refused?.confirmLabel ?? ""}
        tone="primary"
        onConfirm={() => restartConfirm.answer(true)}
        onClose={() => restartConfirm.answer(false)}
      />
    </>
  );
}
