"use client";

import { ActionChip } from "@/components/ui/ActionChip";
import { cx } from "@/lib/cx";

import styles from "./RunningModel.module.css";

interface RunningModelProps {
  // The model running instead of the chosen one, in the name the app shows.
  label: string;
  // The switch back is picked already, or on its way.
  disabled: boolean;
  onSwitchBack: () => void;
  className?: string;
}

// The line under a Model field while the agent runs another model.
export function RunningModel({ label, disabled, onSwitchBack, className }: RunningModelProps) {
  return (
    <div className={cx(styles.line, className)}>
      <span className={styles.text}>Running {label}</span>
      <ActionChip icon="switch" disabled={disabled} onClick={onSwitchBack}>
        Switch back
      </ActionChip>
    </div>
  );
}
