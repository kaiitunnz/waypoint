import type { SessionSettingsController } from "@waypoint/web-core/hooks/useSessionSettings";

import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";

import styles from "./SettingsFooter.module.css";

interface SettingsFooterProps {
  controller: SessionSettingsController;
  onDone: () => void;
  stayOpen?: boolean;
}

export function SettingsFooter({ controller, onDone, stayOpen }: SettingsFooterProps) {
  const { loading, applying, applyFailure, plan, applyDisabled } = controller;
  // An assistant replacement swaps the assistant under the editor, so it always finishes.
  const staysOpen = stayOpen && !controller.assistantReplacementStaged;
  return (
    <div className={styles.footer}>
      {plan.warnings.length > 0 && !loading ? (
        <div className={styles.notes} role="status">
          {plan.warnings.map((warning) => (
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
          variant="primary"
          className={styles.apply}
          disabled={applyDisabled}
          busy={applying}
          onClick={() => {
            void controller.apply({ reload: staysOpen }).then((ok) => {
              if (ok && !staysOpen) onDone();
            });
          }}
        >
          {applying ? "Applying…" : "Apply"}
        </Button>
      </div>
    </div>
  );
}
