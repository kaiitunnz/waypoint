"use client";

import { useId } from "react";

import { Button } from "@/components/ui/Button";
import { Field, PasswordInput, TextInput } from "@/components/ui/Field";

import styles from "./ConnectFields.module.css";

interface ConnectFieldsProps {
  // The server's own name, as the person would have it.
  serverName: string;
  onServerNameChange: (name: string) => void;
  nameError: string;
  password: string;
  onPasswordChange: (password: string) => void;
  passwordError: string;
  autoFocusPassword: boolean;
  busy: boolean;
  // There is an address to sign in to.
  canConnect: boolean;
}

// The end of a sign-in form, under the address: Name, Password and Connect.
export function ConnectFields({
  serverName,
  onServerNameChange,
  nameError,
  password,
  onPasswordChange,
  passwordError,
  autoFocusPassword,
  busy,
  canConnect,
}: ConnectFieldsProps) {
  const nameId = useId();
  const passwordId = useId();
  return (
    <>
      <Field label="Name" htmlFor={nameId}>
        <TextInput
          id={nameId}
          autoComplete="off"
          autoCapitalize="none"
          spellCheck={false}
          placeholder="Optional"
          aria-invalid={nameError ? true : undefined}
          value={serverName}
          onChange={(event) => onServerNameChange(event.target.value)}
        />
        {nameError ? (
          <p className={styles.error} role="alert">
            {nameError}
          </p>
        ) : null}
      </Field>
      <Field label="Password" htmlFor={passwordId}>
        <PasswordInput
          id={passwordId}
          name="password"
          autoComplete="current-password"
          autoFocus={autoFocusPassword}
          data-autofocus={autoFocusPassword || undefined}
          aria-invalid={passwordError ? true : undefined}
          value={password}
          onChange={(event) => onPasswordChange(event.target.value)}
        />
        {passwordError ? (
          <p className={styles.error} role="alert">
            {passwordError}
          </p>
        ) : null}
      </Field>
      <Button variant="primary" block type="submit" busy={busy} disabled={!password || !canConnect}>
        {busy ? "Connecting" : "Connect"}
      </Button>
    </>
  );
}
