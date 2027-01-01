"use client";

import { useState } from "react";

import { errorSentence } from "@waypoint/web-core/errors";
import type { SshConnectOutcome } from "@waypoint/web-core/hooks/useLaunchTargets";

import { Button } from "@/components/ui/Button";
import { Modal } from "@/components/ui/Dialog";
import { Field, PasswordInput } from "@/components/ui/Field";

import styles from "./SshConnectDialog.module.css";

interface SshConnectDialogProps {
  targetName: string;
  onConnect: (password: string) => Promise<SshConnectOutcome>;
  onClose: () => void;
  // Set where something waits on the connection: what goes on once connected.
  verb?: string;
}

// What starts a session, rather than going on with one.
const STARTS = new Set(["launch", "schedule", "resume", "attach"]);

// Asks for a password-auth target's SSH password. It lives in this component's
// state only and is gone when it closes. A modal on touch too: it may stand over a sheet.
export function SshConnectDialog({ targetName, onConnect, onClose, verb }: SshConnectDialogProps) {
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit() {
    if (busy) return;
    setBusy(true);
    setError("");
    const outcome = await onConnect(password);
    setBusy(false);
    if (outcome.connected) {
      onClose();
    } else {
      setError(errorSentence(outcome.detail, "Authentication failed"));
    }
  }

  const body = (
    <div className={styles.form}>
      {verb ? (
        <p>
          {targetName} needs its password before {STARTS.has(verb) ? "a session can start on it" : "this session can go on"}.
        </p>
      ) : null}
      <Field label="SSH password" htmlFor="ssh-password">
        <PasswordInput
          id="ssh-password"
          data-autofocus
          autoComplete="off"
          value={password}
          readOnly={busy}
          aria-invalid={error ? true : undefined}
          onChange={(event) => setPassword(event.target.value)}
        />
      </Field>
      {error ? (
        <p className={styles.error} role="alert">
          {error}
        </p>
      ) : null}
    </div>
  );
  const footer = (
    <>
      <span className={styles.grow} />
      <Button variant="text" onClick={onClose} disabled={busy}>
        Cancel
      </Button>
      <Button variant="primary" busy={busy} disabled={!password} onClick={() => void submit()}>
        {busy ? "Connecting" : verb && verb !== "reconnect" ? `Connect and ${verb}` : "Connect"}
      </Button>
    </>
  );
  return (
    <Modal
      open
      title={`Connect to ${targetName}`}
      onClose={onClose}
      onSubmit={!password || busy ? undefined : () => void submit()}
      footer={footer}
    >
      {body}
    </Modal>
  );
}
