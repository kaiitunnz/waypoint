"use client";

import { useState, type InputHTMLAttributes, type ReactNode, type Ref, type TextareaHTMLAttributes } from "react";

import { useTailAnchor } from "@waypoint/web-core/hooks/useTailAnchor";

import { cx } from "@/lib/cx";

import { Icon } from "./Icon";
import { StagedDot } from "./StagedDot";
import styles from "./Field.module.css";

interface FieldProps {
  label: string;
  htmlFor: string;
  children: ReactNode;
  className?: string;
  staged?: boolean;
}

export function Field({ label, htmlFor, children, className, staged }: FieldProps) {
  return (
    <div className={cx(styles.field, className)}>
      <label className={styles.label} htmlFor={htmlFor}>
        {label}
        {staged ? <StagedDot className={styles.staged} /> : null}
      </label>
      {children}
    </div>
  );
}

// A field's own error, under its control.
export function FieldError({ children }: { children: ReactNode }) {
  return (
    <p className={styles.error} role="alert">
      {children}
    </p>
  );
}

interface TextInputProps extends InputHTMLAttributes<HTMLInputElement> {
  ref?: Ref<HTMLInputElement>;
  mono?: boolean;
}

// A mono field holds a machine string, so the keyboard leaves its text as typed.
const MACHINE = { spellCheck: false, autoCapitalize: "none", autoCorrect: "off" } as const;

export function TextInput({ mono, className, ref, ...rest }: TextInputProps) {
  return <input {...(mono ? MACHINE : null)} {...rest} ref={ref} className={cx(styles.input, mono && styles.mono, className)} />;
}

// A path or command: it shows its end while it is not being edited.
export function TailInput({ ref, ...props }: TextInputProps) {
  const anchor = useTailAnchor(ref, props);
  return <TextInput {...props} {...anchor} />;
}

export function TextArea({ mono, ...props }: Omit<TextareaHTMLAttributes<HTMLTextAreaElement>, "className"> & { mono?: boolean }) {
  return <textarea {...(mono ? MACHINE : null)} {...props} className={cx(styles.input, styles.area, mono && styles.mono)} />;
}

interface SearchInputProps extends TextInputProps {
  // A Clear button shows while the field holds text.
  onClear?: () => void;
  // The smaller field a pointer client gets in a pane.
  compact?: boolean;
  // A control at the field's trailing edge, right of Clear, filling `--accessory`.
  accessory?: ReactNode;
}

export function SearchInput({ className, ref, onClear, compact, accessory, ...rest }: SearchInputProps) {
  return (
    <span className={cx(styles.wrap, compact && styles.compact, className)}>
      <span className={styles.lead}>
        <Icon name="search" size={17} />
      </span>
      <input
        {...rest}
        ref={ref}
        type="search"
        className={cx(styles.input, styles.withLead, onClear && styles.withTrail, accessory != null && styles.withAccessory)}
      />
      {onClear && rest.value ? (
        <button
          type="button"
          className={cx(styles.trail, accessory != null && styles.beforeAccessory)}
          aria-label="Clear"
          onClick={onClear}
        >
          <Icon name="close" size={16} />
        </button>
      ) : null}
      {accessory != null ? <span className={styles.accessory}>{accessory}</span> : null}
    </span>
  );
}

export function PasswordInput({ className, ref, ...rest }: Omit<TextInputProps, "type">) {
  const [shown, setShown] = useState(false);
  return (
    <span className={cx(styles.wrap, className)}>
      <input
        {...rest}
        ref={ref}
        type={shown ? "text" : "password"}
        className={cx(styles.input, styles.withTrail)}
      />
      <button
        type="button"
        className={styles.trail}
        aria-label={shown ? "Hide password" : "Show password"}
        onClick={() => setShown((value) => !value)}
      >
        <Icon name={shown ? "eye-off" : "eye"} size={18} />
      </button>
    </span>
  );
}
