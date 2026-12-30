"use client";

import { useRef, useState, type InputHTMLAttributes, type RefObject } from "react";
import { flushSync } from "react-dom";

import { launchableAgents } from "@waypoint/web-core/backends";
import { insertExample } from "@waypoint/web-core/searchSyntax";

import { SearchInput } from "@/components/ui/Field";
import { Flyout } from "@/components/ui/Flyout";
import { Icon } from "@/components/ui/Icon";
import { cx } from "@/lib/cx";
import { useShellData } from "@/lib/shell-data";

import { SearchSyntax } from "./SearchSyntax";
import styles from "./SessionSearchField.module.css";

type SessionSearchFieldProps = Omit<
  InputHTMLAttributes<HTMLInputElement>,
  "value" | "onChange" | "type" | "className"
> & {
  value: string;
  onChange: (value: string) => void;
  inputRef?: RefObject<HTMLInputElement | null>;
  className?: string;
};

// How the reference was opened: a pointer leaves the focus in the field, a key
// moves it into the reference.
type Opened = "pointer" | "keyboard" | null;

// The session search field: Clear, and a "?" that shows the query syntax.
export function SessionSearchField({ value, onChange, inputRef, className, ...rest }: SessionSearchFieldProps) {
  const { catalog } = useShellData();
  const [opened, setOpened] = useState<Opened>(null);
  const open = opened !== null;
  const wrap = useRef<HTMLDivElement>(null);
  const help = useRef<HTMLButtonElement>(null);
  const own = useRef<HTMLInputElement>(null);
  const field = inputRef ?? own;

  function pick(example: string) {
    const next = insertExample(value, example);
    // Rendered before the focus below: a closing sheet hands the focus back to its
    // opener, and iOS raises the keyboard only for a focus made while a tap is handled.
    flushSync(() => {
      onChange(next);
      setOpened(null);
    });
    field.current?.focus();
    field.current?.setSelectionRange(next.length, next.length);
  }

  return (
    <div ref={wrap} className={className}>
      <SearchInput
        {...rest}
        ref={field}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        onClear={() => {
          onChange("");
          field.current?.focus();
        }}
        accessory={
          <button
            ref={help}
            type="button"
            className={cx(styles.help, open && styles.open)}
            aria-label="Search syntax"
            title="Search syntax"
            aria-haspopup="dialog"
            aria-expanded={open}
            onMouseDown={(event) => event.preventDefault()}
            onClick={(event) => setOpened(open ? null : event.detail === 0 ? "keyboard" : "pointer")}
          >
            <span>
              <Icon name="help" size={18} />
            </span>
          </button>
        }
      />
      <Flyout
        open={open}
        onClose={() => setOpened(null)}
        triggerRef={help}
        anchorRef={wrap}
        title="Search syntax"
        align="auto"
        width={480}
        autoFocus={false}
        claimEscape
        flush
      >
        <SearchSyntax agents={launchableAgents(catalog.ids(), catalog)} onPick={pick} focusFirst={opened === "keyboard"} />
      </Flyout>
    </div>
  );
}
