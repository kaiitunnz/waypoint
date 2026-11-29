"use client";

import { applyEnvEntries, settingsEnvEntries } from "@waypoint/web-core/session/settingsEnv";
import type { SessionSettingsController } from "@waypoint/web-core/hooks/useSessionSettings";

import { EnvRows } from "@/components/launch/EnvRows";
import { StagedDot } from "@/components/ui/StagedDot";

import styles from "./SettingsEnv.module.css";

interface SettingsEnvProps {
  controller: SessionSettingsController;
  disabled: boolean;
}

// A stored value is never fetched, so an existing row shows a mask and every value typed is masked.
export function SettingsEnv({ controller, disabled }: SettingsEnvProps) {
  const { existingEnv, newEnv, hiddenEnvKeys, changed } = controller;
  const entries = settingsEnvEntries(existingEnv, newEnv, hiddenEnvKeys);
  return (
    <div className={styles.env}>
      <span className={styles.label}>
        Environment variables
        {changed.env ? <StagedDot className={styles.dot} /> : null}
      </span>
      <EnvRows
        entries={entries}
        disabled={disabled}
        valuesHidden
        onChange={(next) => {
          const applied = applyEnvEntries(next, existingEnv);
          controller.setExistingEnv(applied.existing);
          controller.setNewEnv(applied.added);
        }}
      />
    </div>
  );
}
