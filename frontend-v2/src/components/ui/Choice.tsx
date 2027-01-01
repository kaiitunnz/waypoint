"use client";

import { useId, useRef, useState, type RefObject } from "react";

import { cx } from "@/lib/cx";
import { usePointerUI } from "@/lib/layout";

import { Sheet } from "./Dialog";
import { Field } from "./Field";
import { Flyout } from "./Flyout";
import { Icon } from "./Icon";
import { Menu, MenuItem } from "./Popover";
import { Select } from "./Select";
import { SettingsRow } from "./Settings";
import { useInSheet } from "./useStackedSheet";
import styles from "./Choice.module.css";

export interface ChoiceOption {
  value: string;
  label: string;
  // The item's own data that tells it from another of the same name, such as a thread's time and first words,
  // shown under it in the touch picker. Never a description of the option.
  identity?: string;
  disabled?: boolean;
}

// The longest list that opens as a menu inside a sheet; a longer one takes the sheet's place.
export const MENU_MAX = 7;

// Whether a touch picker is a menu at its row: a short list, opened from a sheet, with labels alone.
function useMenuPicker(options: ChoiceOption[]): boolean {
  return useInSheet() && options.length <= MENU_MAX && !options.some((option) => option.identity);
}

interface ChoiceFieldProps {
  label: string;
  value: string;
  options: ChoiceOption[];
  onChange: (value: string) => void;
  disabled?: boolean;
}

// One choice from a short list: a labelled select on a pointer client, and on
// touch a row with the current value that opens a sheet of the options.
export function ChoiceField({ label, value, options, onChange, disabled }: ChoiceFieldProps) {
  const pointer = usePointerUI();
  const id = useId();
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useMenuPicker(options);
  const current = options.find((option) => option.value === value);
  const choose = (next: string) => {
    // A menu takes the focused option with it.
    trigger.current?.focus({ preventScroll: true });
    setOpen(false);
    onChange(next);
  };

  if (pointer) {
    return (
      <Field label={label} htmlFor={id}>
        <Select id={id} value={value} disabled={disabled} onChange={(event) => onChange(event.target.value)}>
          {options.map((option) => (
            <option key={option.value} value={option.value} disabled={option.disabled}>
              {option.label}
            </option>
          ))}
        </Select>
      </Field>
    );
  }
  return (
    <>
      <SettingsRow label={label} detail={current?.label ?? value} disabled={disabled} menu={menu} buttonRef={trigger} onPress={() => setOpen((shown) => !shown)} />
      <TouchPicker menu={menu} open={open} trigger={trigger} title={label} value={value} options={options} onClose={() => setOpen(false)} onChange={choose} />
    </>
  );
}

interface ChoiceRowProps {
  label: string;
  value: string;
  options: ChoiceOption[];
  onChange: (value: string) => void;
  disabled?: boolean;
  staged?: boolean;
  // Called as the picker opens, for options loaded on demand.
  onOpen?: () => void;
}

// A choice as a row showing its current value: a menu on a pointer client, a sheet of the
// options on touch. For forms that are rows on every client.
export function ChoiceRow({ label, value, options, onChange, disabled, staged, onOpen }: ChoiceRowProps) {
  const pointer = usePointerUI();
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useMenuPicker(options);
  const current = options.find((option) => option.value === value);
  const choose = (next: string) => {
    // A menu takes the focused option with it.
    trigger.current?.focus({ preventScroll: true });
    setOpen(false);
    onChange(next);
  };
  return (
    <>
      <SettingsRow
        label={label}
        detail={current?.label ?? value}
        disabled={disabled}
        staged={staged}
        menu={pointer || menu}
        buttonRef={trigger}
        onPress={() => {
          if (!open) onOpen?.();
          setOpen((shown) => !shown);
        }}
      />
      {pointer ? (
        <Flyout open={open} onClose={() => setOpen(false)} triggerRef={trigger} title={label} width={260} align="right" flush>
          <Menu label={label}>
            {options.map((option) => (
              <MenuItem key={option.value} selected={option.value === value} disabled={option.disabled} onSelect={() => choose(option.value)}>
                {option.label}
              </MenuItem>
            ))}
          </Menu>
        </Flyout>
      ) : (
        <TouchPicker menu={menu} open={open} trigger={trigger} title={label} value={value} options={options} onClose={() => setOpen(false)} onChange={choose} />
      )}
    </>
  );
}

interface TouchPickerProps {
  // A menu at the row, else a sheet.
  menu: boolean;
  trigger: RefObject<HTMLButtonElement | null>;
  open: boolean;
  title: string;
  value: string;
  options: ChoiceOption[];
  onClose: () => void;
  onChange: (value: string) => void;
}

// The touch picker: the current option takes a fill and a check.
function TouchPicker({ menu, trigger, open, title, value, options, onClose, onChange }: TouchPickerProps) {
  if (menu) {
    return (
      <Flyout open={open} onClose={onClose} triggerRef={trigger} title={title} width={250} align="right" flush menu={options.length}>
        <Menu label={title}>
          {options.map((option) => (
            <MenuItem key={option.value} selected={option.value === value} disabled={option.disabled} onSelect={() => onChange(option.value)}>
              <span className={styles.menuCheck}>{option.value === value ? <Icon name="check" size={18} /> : null}</span>
              {option.label}
            </MenuItem>
          ))}
        </Menu>
      </Flyout>
    );
  }
  return (
    <Sheet open={open} onClose={onClose} title={title} flush>
      <ul className={styles.list} role="listbox" aria-label={title}>
        {options.map((option) => {
          const selected = option.value === value;
          return (
            <li key={option.value} role="none">
              <button
                type="button"
                role="option"
                aria-selected={selected}
                disabled={option.disabled}
                className={cx(styles.option, selected && styles.selected)}
                onClick={() => onChange(option.value)}
              >
                <span className={styles.check}>{selected ? <Icon name="check" size={18} /> : null}</span>
                <span className={styles.text}>
                  <span className={styles.label}>{option.label}</span>
                  {option.identity ? <span className={styles.identity}>{option.identity}</span> : null}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    </Sheet>
  );
}
