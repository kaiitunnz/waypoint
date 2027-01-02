import Link from "next/link";
import type { ReactNode, Ref } from "react";

import { cx } from "@/lib/cx";

import { Icon } from "./Icon";
import { Cut } from "./Reveal";
import { SegmentedControl, type Segment } from "./SegmentedControl";
import { StagedDot } from "./StagedDot";
import { Toggle } from "./Toggle";
import styles from "./Settings.module.css";

export function SettingsSection({ title, children }: { title?: ReactNode; children: ReactNode }) {
  return (
    <section>
      {title ? <h3 className={styles.heading}>{title}</h3> : null}
      <div className={styles.rows}>{children}</div>
    </section>
  );
}

interface SettingsRowProps {
  label: ReactNode;
  // The current value, read-only.
  detail?: ReactNode;
  control?: ReactNode;
  href?: string;
  onNavigate?: () => void;
  // Opens a picker or editor over the current view; the row then ends in a chevron too.
  onPress?: () => void;
  // The press opens a menu at the row, which its mark says.
  menu?: boolean;
  // The press acts at once, so the row has no mark.
  action?: boolean;
  // The detail is a machine string, such as a path.
  mono?: boolean;
  disabled?: boolean;
  staged?: boolean;
  // The button of a pressable row, for a popover that anchors to it.
  buttonRef?: Ref<HTMLButtonElement>;
}

export function SettingsRow({ label, detail, control, href, onNavigate, onPress, menu, action, mono, disabled, staged, buttonRef }: SettingsRowProps) {
  const valued = detail ? styles.valued : undefined;
  const content = (
    <>
      <span className={styles.label}>{label}</span>
      {staged ? <StagedDot className={styles.staged} /> : null}
      {detail ? (
        <Cut className={cx(styles.detail, mono && styles.mono)} text={typeof detail === "string" ? detail : null} mono={mono}>
          {detail}
        </Cut>
      ) : null}
      {control}
      {href || (onPress && !action) ? (
        <span className={styles.chev} aria-hidden="true">
          <Icon name={menu ? "chevrons-up-down" : "chevron-right"} size={16} strokeWidth={2} />
        </span>
      ) : null}
    </>
  );
  if (onPress) {
    return (
      <button ref={buttonRef} type="button" className={cx(styles.row, styles.pressable, styles.button, valued)} onClick={onPress} disabled={disabled}>
        {content}
      </button>
    );
  }
  return href ? (
    <Link href={href} className={cx(styles.row, styles.pressable, valued)} onNavigate={onNavigate}>
      {content}
    </Link>
  ) : (
    <div className={cx(styles.row, valued)}>{content}</div>
  );
}

export function SwitchRow({ label, checked, onChange }: { label: string; checked: boolean; onChange: (checked: boolean) => void }) {
  return (
    // A label, so a press anywhere on the row toggles the switch once.
    <label className={cx(styles.row, styles.pressable)}>
      <span className={styles.label}>{label}</span>
      <Toggle label={label} checked={checked} onChange={onChange} />
    </label>
  );
}

export function PickerRow<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: T;
  options: Segment<T>[];
  onChange: (value: T) => void;
}) {
  return <SettingsRow label={label} control={<SegmentedControl label={label} value={value} onChange={onChange} segments={options} />} />;
}

export function LinkRow({ label, detail, href, onNavigate }: { label: string; detail?: ReactNode; href: string; onNavigate?: () => void }) {
  return <SettingsRow label={label} detail={detail} href={href} onNavigate={onNavigate} />;
}
