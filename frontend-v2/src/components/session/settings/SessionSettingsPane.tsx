"use client";

import { useEffect } from "react";

import type { AssistantSettingsSource, SessionRecord } from "@waypoint/web-core/types";

import { SessionSettings } from "./SessionSettings";
import styles from "./SessionSettingsPane.module.css";

interface SessionSettingsPaneProps {
  session: SessionRecord;
  assistant?: AssistantSettingsSource;
  onApplied: (session: SessionRecord) => void;
  onDone: () => void;
  // A change is going through; the pane stays until it has been seen to end.
  onBusyChange: (busy: boolean) => void;
}

function BusyReport({ busy, onBusyChange }: { busy: boolean; onBusyChange: (busy: boolean) => void }) {
  useEffect(() => {
    onBusyChange(busy);
    return () => onBusyChange(false);
  }, [busy, onBusyChange]);
  return null;
}

// A session's settings pushed into the side pane: the fields scroll above the footer.
export function SessionSettingsPane({ session, assistant, onApplied, onDone, onBusyChange }: SessionSettingsPaneProps) {
  return (
    <SessionSettings
      session={session}
      assistant={assistant}
      onApplied={onApplied}
      onDone={onDone}
      layout={({ fields, footer, busy }) => (
        <div className={styles.pane}>
          <BusyReport busy={busy} onBusyChange={onBusyChange} />
          <div className={styles.fields}>{fields}</div>
          <div className={styles.footer}>{footer}</div>
        </div>
      )}
    />
  );
}
