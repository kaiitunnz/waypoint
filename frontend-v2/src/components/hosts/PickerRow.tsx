import type { ReactNode } from "react";

import { Icon } from "@/components/ui/Icon";
import { Cut } from "@/components/ui/Reveal";
import { StatusLamp, type LampState } from "@/components/ui/StatusLamp";
import { cx } from "@/lib/cx";

import styles from "./HostPicker.module.css";

export interface PickerRowEnd {
  // Shown at the row's end in place of the chevron, and pressed with the row.
  mark?: ReactNode;
  // Buttons of the row's own, beside it.
  controls?: ReactNode;
}

interface PickerRowProps extends PickerRowEnd {
  lamp: LampState;
  name: string;
  // A short word beside the name.
  note?: ReactNode;
  address: string;
  selected?: boolean;
  dim?: boolean;
  onPress: () => void;
}

// One server or target of a picker's list. Every row ends in a cell of one width, so the
// addresses share a right edge.
export function PickerRow({ lamp, name, note, address, selected, dim, onPress, mark, controls }: PickerRowProps) {
  // Controls are buttons of their own, so they stand outside the row's.
  const beside = controls != null;
  const end = <span className={styles.end}>{beside ? controls : (mark ?? <Icon name="chevron-right" size={14} strokeWidth={2} />)}</span>;
  return (
    <li className={cx(styles.item, dim && styles.offline, selected && styles.selected)}>
      <button
        type="button"
        className={cx(styles.row, beside && styles.beside)}
        aria-current={selected ? "true" : undefined}
        onClick={onPress}
      >
        <StatusLamp state={lamp} size="sm" label={lamp} />
        <span className={styles.nameCell}>
          <span className={styles.name}>{name}</span>
          {note ? <small>{note}</small> : null}
        </span>
        <Cut className={cx(styles.address, "mono")} text={address} mono />
        {beside ? null : end}
      </button>
      {beside ? end : null}
    </li>
  );
}
