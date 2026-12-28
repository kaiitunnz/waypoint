"use client";

import type { AssistantSettingsSource, SessionRecord } from "@waypoint/web-core/types";

import { Dialog } from "@/components/ui/Dialog";
import { useSessionsData } from "@/lib/shell-data";

import { SessionSettings } from "./SessionSettings";
import styles from "./SessionSettingsDialog.module.css";

interface SessionSettingsDialogProps {
  session: SessionRecord;
  assistant?: AssistantSettingsSource;
  onApplied: (session: SessionRecord) => void;
  onClose: () => void;
}

export function SessionSettingsDialog({ session, assistant, onApplied, onClose }: SessionSettingsDialogProps) {
  const { sessions } = useSessionsData();
  // `session` is the record the dialog opened with.
  const current = sessions?.find((item) => item.id === session.id) ?? session;
  return (
    <SessionSettings
      session={current}
      assistant={assistant}
      onApplied={onApplied}
      onDone={onClose}
      layout={({ fields, footer, busy, submit }) => (
        <Dialog
          open
          // Closing while a change is going through would leave its outcome unseen.
          onClose={busy ? () => undefined : onClose}
          title="Settings"
          subtitle={<span className={styles.session}>{session.title || "Session"}</span>}
          size="lg"
          footer={footer}
          onSubmit={busy ? undefined : submit}
        >
          {fields}
        </Dialog>
      )}
    />
  );
}
