"use client";

import { useEffect, useMemo, type ReactNode } from "react";

import { assistantSettingsControls, useSessionSettings } from "@waypoint/web-core/hooks/useSessionSettings";
import type { AssistantSettingsSource, SessionRecord } from "@waypoint/web-core/types";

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
  // The editor is finished, applied or not.
  onDone: () => void;
  onBusyChange?: (busy: boolean) => void;
  // The draft holds a change not yet applied.
  onStagedChange?: (staged: boolean) => void;
  // Places the form's parts: the side pane, or a dialog with its own footer.
  layout: (parts: { fields: ReactNode; footer: ReactNode; busy: boolean }) => ReactNode;
}

// Reads the session as it is when it opens, so a pane that stays open does not refresh it
// under an edit.
export function SessionSettings({ session, assistant, onApplied, onDone, onBusyChange, onStagedChange, layout }: SessionSettingsProps) {
  const { host, token, catalog } = useShellData();
  const assistantControls = useMemo(() => (assistant ? assistantSettingsControls(assistant) : undefined), [assistant]);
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
  });
  const { loading, loadError, applying, dirty } = controller;
  useEffect(() => {
    onBusyChange?.(applying);
    return () => onBusyChange?.(false);
  }, [applying, onBusyChange]);
  // Until the session's values are in, the blank draft differs from them.
  const staged = dirty && !loading && !loadError;
  useEffect(() => {
    onStagedChange?.(staged);
    return () => onStagedChange?.(false);
  }, [staged, onStagedChange]);

  const fields = loading ? (
    <p className={styles.note}>Loading settings…</p>
  ) : loadError ? (
    <p className={styles.error} role="alert">
      {loadError}
    </p>
  ) : (
    <SettingsFields controller={controller} catalog={catalog} session={session} assistant={assistant} />
  );
  return layout({
    fields,
    footer: <SettingsFooter controller={controller} onDone={onDone} />,
    busy: applying,
  });
}
