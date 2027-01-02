"use client";

import { useId } from "react";

import { Field, FieldError, PasswordInput, TextInput } from "@/components/ui/Field";

interface FieldProps {
  value: string;
  onChange: (value: string) => void;
  error: string;
  autoFocus?: boolean;
}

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
