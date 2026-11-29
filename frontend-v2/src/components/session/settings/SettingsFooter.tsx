import type { SessionSettingsController } from "@waypoint/web-core/hooks/useSessionSettings";
import { shownApplyError } from "@waypoint/web-core/session/settingsFields";

import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";

import styles from "./SettingsFooter.module.css";

interface SettingsFooterProps {
  controller: SessionSettingsController;
  onDone: () => void;
  // Apply keeps the editor open and reloads it instead of calling `onDone`.
  stayOpen?: boolean;
}

export function SettingsFooter({ controller, onDone, stayOpen }: SettingsFooterProps) {
  const { loading, loadError, applying, applyError, partialSuccess, plan, applyDisabled } = controller;
  const failure = shownApplyError(applyError, loadError, partialSuccess);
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
      {failure ? (
        <p className={styles.error} role="alert">
          {failure}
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
            void controller.apply({ reload: stayOpen }).then((ok) => {
              if (ok && !stayOpen) onDone();
            });
          }}
        >
          {applying ? "Applying…" : "Apply"}
        </Button>
      </div>
    </div>
  );
}
