"use client";

import type { ReactNode } from "react";

import { Icon } from "@/components/ui/Icon";
import { MenuButton } from "@/components/ui/MenuButton";
import { StatusLamp } from "@/components/ui/StatusLamp";
import { cx } from "@/lib/cx";

import styles from "./ExitedGroup.module.css";
import { PagingFooter } from "./PagingFooter";
import type { ExitedPaging } from "./useExitedPage";

interface ExitedGroupProps {
  count: number;
  // Shortens the heading to "3 exited".
  short?: boolean;
  divided?: boolean;
  open: boolean;
  onToggle: () => void;
  // What the menu offers to delete, one entry per server.
  deletions?: { id: string; label: string }[];
  onDelete?: (id: string) => void;
  children: ReactNode;
  paging: ExitedPaging;
}

interface ExitedToggleProps {
  label: string;
  open: boolean;
  onToggle: () => void;
  className?: string;
}

export function ExitedToggle({ label, open, onToggle, className }: ExitedToggleProps) {
  return (
    <button type="button" className={cx(styles.toggle, className)} aria-expanded={open} onClick={onToggle}>
      <StatusLamp state="exited" />
      <span className={styles.label}>{label}</span>
      <span className={open ? styles.open : undefined}>
        <Icon name="chevron-right" size={16} strokeWidth={2} />
      </span>
    </button>
  );
}

// "Delete exited" lives in the menu, never as a loud button.
export function ExitedGroup({ count, short, divided, open, onToggle, deletions = [], onDelete, children, paging }: ExitedGroupProps) {
  return (
    <section className={cx(styles.group, divided && styles.divided)}>
      <div className={styles.line}>
        <ExitedToggle
          label={short ? `${count} exited` : `${count} exited session${count === 1 ? "" : "s"}`}
          open={open}
          onToggle={onToggle}
        />
        {onDelete && deletions.length > 0 ? (
          <MenuButton
            label="Exited sessions actions"
            title="Exited sessions"
            subtitle={`${count} exited`}
            items={deletions.map((deletion) => ({ ...deletion, tone: "danger" as const }))}
            onSelect={onDelete}
          />
        ) : null}
      </div>
      {open ? (
        <div>
          {children}
          <PagingFooter paging={paging} loadingText="Loading older sessions…" />
        </div>
      ) : null}
    </section>
  );
}
