"use client";

import { useId, type ReactNode } from "react";

import { Field, PasswordInput, TextInput } from "@/components/ui/Field";

import styles from "./Fields.module.css";

export function FieldError({ children }: { children: ReactNode }) {
  return (
    <p className={styles.error} role="alert">
      {children}
    </p>
  );
}

interface FieldProps {
  value: string;
  onChange: (value: string) => void;
  error: string;
  autoFocus?: boolean;
}

// A server's name, on the forms that sign in to one or edit one.
export function NameField({ value, onChange, error, autoFocus, placeholder }: FieldProps & { placeholder?: string }) {
  const id = useId();
  return (
    <Field label="Name" htmlFor={id}>
      <TextInput
        id={id}
        autoComplete="off"
        autoCapitalize="none"
        spellCheck={false}
        placeholder={placeholder}
        data-autofocus={autoFocus || undefined}
        aria-invalid={error ? true : undefined}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
      {error ? <FieldError>{error}</FieldError> : null}
    </Field>
  );
}

// A server's password.
export function PasswordField({ value, onChange, error, autoFocus }: FieldProps) {
  const id = useId();
  return (
    <Field label="Password" htmlFor={id}>
      <PasswordInput
        id={id}
        name="password"
        autoComplete="current-password"
        autoFocus={autoFocus}
        data-autofocus={autoFocus || undefined}
        aria-invalid={error ? true : undefined}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
      {error ? <FieldError>{error}</FieldError> : null}
    </Field>
  );
}
