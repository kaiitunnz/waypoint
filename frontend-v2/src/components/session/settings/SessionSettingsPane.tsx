"use client";

import type { AssistantSettingsSource, SessionRecord } from "@waypoint/web-core/types";

import { SessionSettings } from "./SessionSettings";
import styles from "./SessionSettingsPane.module.css";

interface SessionSettingsPaneProps {
  session: SessionRecord;
  assistant?: AssistantSettingsSource;
  onApplied: (session: SessionRecord) => void;
  onDone: () => void;
  onBusyChange: (busy: boolean) => void;
  onStagedChange: (staged: boolean) => void;
}

export function SessionSettingsPane({ session, assistant, onApplied, onDone, onBusyChange, onStagedChange }: SessionSettingsPaneProps) {
  return (
    <SessionSettings
      session={session}
      assistant={assistant}
      onApplied={onApplied}
      onDone={onDone}
      stayOpen
      onBusyChange={onBusyChange}
      onStagedChange={onStagedChange}
      layout={({ fields, footer }) => (
        <div className={styles.pane}>
          <div className={styles.fields}>{fields}</div>
          <div className={styles.footer}>{footer}</div>
        </div>
      )}
    />
  );
}
