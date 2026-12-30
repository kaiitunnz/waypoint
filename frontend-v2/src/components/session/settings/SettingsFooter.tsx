import type { Ref } from "react";

import type { SessionSettingsController } from "@waypoint/web-core/hooks/useSessionSettings";

import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";

import styles from "./SettingsFooter.module.css";

// What a replacement leaves behind, in this app's word for a stopped session.
const REPLACED = "The current conversation is kept as an exited session.";

interface SettingsFooterProps {
  controller: SessionSettingsController;
  onDone: () => void;
  // Applies the staged changes; a dialog's Enter runs the same action.
  onApply: () => void;
  applyRef?: Ref<HTMLButtonElement>;
}

export function SettingsFooter({ controller, onDone, onApply, applyRef }: SettingsFooterProps) {
  const { loading, applying, applyFailure, plan, applyDisabled } = controller;
  const warnings = plan.kind === "assistant-replace" ? [REPLACED] : plan.warnings;
  return (
    <div className={styles.footer}>
      {warnings.length > 0 && !loading ? (
        <div className={styles.notes} role="status">
          {warnings.map((warning) => (
            <p key={warning} className={styles.warn}>
              <Icon name="alert" size={16} />
              <span>{warning}</span>
            </p>
          ))}
        </div>
      ) : null}
      {applyFailure ? (
        <p className={styles.error} role="alert">
          {applyFailure}
        </p>
      ) : null}
      <div className={styles.actions}>
        <Button variant="text" disabled={applying} onClick={onDone}>
          Cancel
        </Button>
        <Button
          ref={applyRef}
          variant="primary"
          className={styles.apply}
          disabled={applyDisabled}
          busy={applying}
          onClick={onApply}
        >
          {applying ? "Applying…" : "Apply"}
        </Button>
      </div>
    </div>
  );
}
