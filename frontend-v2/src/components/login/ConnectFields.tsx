"use client";

import { NameField, PasswordField } from "@/components/hosts/ServerFields";
import { Button } from "@/components/ui/Button";

interface ConnectFieldsProps {
  // The Name field's text.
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
  // Set for a saved server whose sign-in ran out.
  onRemove?: () => void;
}

// The end of a sign-in form, under the address: Name, Password, Connect and Remove from list.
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
  onRemove,
}: ConnectFieldsProps) {
  return (
    <>
      <NameField value={serverName} onChange={onServerNameChange} error={nameError} placeholder="Optional" />
      <PasswordField value={password} onChange={onPasswordChange} error={passwordError} autoFocus={autoFocusPassword} />
      <Button variant="primary" block type="submit" busy={busy} disabled={!password || !canConnect}>
        {busy ? "Connecting" : "Connect"}
      </Button>
      {onRemove ? (
        <Button variant="text" size="sm" onClick={onRemove}>
          Remove from list
        </Button>
      ) : null}
    </>
  );
}
