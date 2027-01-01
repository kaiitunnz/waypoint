"use client";

import { useEffect, useId, useRef, useState, type KeyboardEvent, type RefObject } from "react";

import { ActionChip } from "@/components/ui/ActionChip";
import { Flyout } from "@/components/ui/Flyout";
import { Icon } from "@/components/ui/Icon";
import { LoadFailed } from "@/components/ui/LoadFailed";
import { cx } from "@/lib/cx";

import { EventTime } from "../cards/EventTime";

import styles from "./ForkPicker.module.css";

export interface PickerRow<T> {
  value: T;
  label: string;
  // Set on a message and on the compaction.
  ts?: string | null;
}

interface ForkPickerProps<T> {
  title: string;
  trigger: RefObject<HTMLButtonElement | null>;
  // The popover's, which opens flush with its trigger.
  width: number;
  rows: PickerRow<T>[];
  // Rows under their own heading, after the others.
  group?: { heading: string; rows: PickerRow<T>[] };
  selected: T;
  isSame: (a: T, b: T) => boolean;
  onPick: (value: T) => void;
  onClose: () => void;
  // Reads the messages before those listed.
  onOlder: (() => void) | null;
  loadingOlder: boolean;
  error: string | null;
  onRetry: () => void;
}

// One end of a fork: a popover on a pointer client, a sheet on touch.
export function ForkPicker<T>(props: ForkPickerProps<T> & { open: boolean }) {
  const { open, title, trigger, width, onClose } = props;
  return (
    <Flyout open={open} onClose={onClose} triggerRef={trigger} title={title} width={width} align="left" flush>
      <Choices {...props} />
    </Flyout>
  );
}

function Choices<T>({ title, rows, group, selected, isSame, onPick, onOlder, loadingOlder, error, onRetry }: ForkPickerProps<T>) {
  const list = useRef<HTMLUListElement>(null);
  const options = () => Array.from(list.current?.querySelectorAll<HTMLElement>('[role="option"]') ?? []);
  // The number of rows there were when older ones were asked for.
  const asked = useRef<number | null>(null);
  const heading = useId();
  // The list is one tab stop: the row last focused, else the chosen one.
  const [focused, setFocused] = useState<number | null>(null);
  const listed = [...rows, ...(group?.rows ?? [])];
  const chosenAt = listed.findIndex((item) => isSame(item.value, selected));
  const stop = focused !== null && focused < listed.length ? focused : Math.max(0, chosenAt);

  // The last page takes the chip away, and the focus it held with it: the first new row has it.
  useEffect(() => {
    if (onOlder || asked.current === null) return;
    const rows = options();
    const next = rows[asked.current] ?? rows.at(-1);
    asked.current = null;
    if (document.activeElement === document.body) next?.focus();
  });

  // The popover takes the focus once it is placed; the chosen row has it after that.
  useEffect(() => {
    const frame = requestAnimationFrame(() => list.current?.querySelector<HTMLElement>('[aria-selected="true"]')?.focus());
    return () => cancelAnimationFrame(frame);
  }, []);

  const move = (event: KeyboardEvent<HTMLUListElement>) => {
    const found = options();
    const at = found.indexOf(event.target as HTMLElement);
    const next =
      event.key === "ArrowDown" ? at + 1 : event.key === "ArrowUp" ? at - 1 : event.key === "Home" ? 0 : event.key === "End" ? found.length - 1 : null;
    if (at < 0 || next === null) return;
    event.preventDefault();
    found[Math.min(found.length - 1, Math.max(0, next))].focus();
  };

  const row = ({ value, label, ts }: PickerRow<T>, index: number) => {
    const chosen = isSame(value, selected);
    return (
      <li key={`${label}-${index}`} role="none">
        <button
          type="button"
          role="option"
          aria-selected={chosen}
          tabIndex={index === stop ? 0 : -1}
          className={cx(styles.option, chosen && styles.selected)}
          onFocus={() => setFocused(index)}
          onClick={() => onPick(value)}
        >
          <span className={styles.text}>{label}</span>
          {ts ? <EventTime className={styles.time} ts={ts} /> : null}
          <span className={styles.check} aria-hidden="true">
            {chosen ? <Icon name="check" size={15} strokeWidth={2.2} /> : null}
          </span>
        </button>
      </li>
    );
  };

  return (
    <>
      <ul ref={list} className={styles.list} role="listbox" aria-label={title} onKeyDown={move}>
        {rows.map(row)}
        {group?.rows.length ? (
          <li role="group" aria-labelledby={heading}>
            <div id={heading} className={styles.heading}>
              {group.heading}
            </div>
            <ul className={styles.group} role="none">
              {group.rows.map((item, index) => row(item, rows.length + index))}
            </ul>
          </li>
        ) : null}
      </ul>
      {onOlder ? (
        <div className={styles.older}>
          <ActionChip
            aria-disabled={loadingOlder}
            onClick={() => {
              asked.current = options().length;
              onOlder();
            }}
          >
            {loadingOlder ? "Loading older messages…" : "Load older messages"}
          </ActionChip>
        </div>
      ) : null}
      {error ? <LoadFailed line title="Couldn't load the messages" detail={error} onRetry={onRetry} /> : null}
    </>
  );
}
