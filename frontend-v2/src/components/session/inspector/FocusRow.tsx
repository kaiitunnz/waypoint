import { Toggle } from "@/components/ui/Toggle";

import styles from "./FocusRow.module.css";

interface FocusRowProps {
  on: boolean;
  busy: boolean;
  onChange: (on: boolean) => void;
}

export function FocusRow({ on, busy, onChange }: FocusRowProps) {
  return (
    <div className={styles.row}>
      <span className={styles.label}>Focus</span>
      <Toggle label="Focus" checked={on} disabled={busy} onChange={onChange} />
    </div>
  );
}
