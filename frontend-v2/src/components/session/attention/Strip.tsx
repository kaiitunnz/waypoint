"use client";

import type { ReactNode, Ref } from "react";

import { Icon } from "@/components/ui/Icon";
import { cx } from "@/lib/cx";

import { ShellPrompt } from "../cards/CommandText";
import styles from "./Strip.module.css";

interface StripProps {
  glyph: ReactNode;
  label: ReactNode;
  // The label is a shell command: machine text, after its prompt.
  command?: boolean;
  meta?: ReactNode;
  count?: ReactNode;
  ariaLabel: string;
  // Shown in place of the chevron on a strip whose press acts at once. Any other strip opens its list.
  action?: string;
  open?: boolean;
  disabled?: boolean;
  onToggle: () => void;
  ref?: Ref<HTMLButtonElement>;
}

export function Strip({ glyph, label, command, meta, count, ariaLabel, action, open, disabled, onToggle, ref }: StripProps) {
  return (
    <button
      ref={ref}
      type="button"
      className={styles.strip}
      aria-expanded={action ? undefined : open}
      aria-haspopup={action ? undefined : "dialog"}
      aria-label={ariaLabel}
      disabled={disabled}
      onClick={onToggle}
    >
      <span className={styles.glyph} aria-hidden>
        {glyph}
      </span>
      <span className={cx(styles.label, command && styles.command)}>
        {command ? (
          <>
            <ShellPrompt />{" "}
          </>
        ) : null}
        {label}
      </span>
      {meta ? <span className={styles.meta}>{meta}</span> : null}
      {count !== undefined ? <span className={styles.count}>{count}</span> : null}
      {action ? (
        <span className={styles.action} aria-hidden>
          {action}
        </span>
      ) : (
        <span className={styles.chevron} aria-hidden>
          <Icon name="chevron-up" size={16} />
        </span>
      )}
    </button>
  );
}
