"use client";

import { useId, type FormEvent } from "react";

import type { ProbeStatus } from "@waypoint/web-core/hooks/useBackendProbe";
import { revealRegionProps } from "@waypoint/web-core/revealField";

import { Button } from "@/components/ui/Button";
import { Field, PasswordInput, TextInput } from "@/components/ui/Field";
import { Icon } from "@/components/ui/Icon";
import { StatusLamp, type LampState } from "@/components/ui/StatusLamp";
import { cx } from "@/lib/cx";
import { PROBE_LABEL } from "@/lib/probe";

import styles from "./SignInForm.module.css";

interface SignInFormProps {
  name: string;
  protocol: string;
  hostname: string;
  portText: string;
  portValid: boolean;
  // A finished host and a valid port.
  canConnect: boolean;
  autoFocusPassword: boolean;
  onPortChange: (text: string) => void;
  onChangeHost: () => void;
  probe: ProbeStatus;
  password: string;
  onPasswordChange: (password: string) => void;
  onSubmit: () => void;
  busy: boolean;
  error: string;
}

const PROBE_LAMP: Record<ProbeStatus, LampState> = {
  idle: "unknown",
  checking: "unknown",
  reachable: "online",
  unreachable: "error",
  "needs-https": "offline",
};

export function SignInForm({
  name,
  protocol,
  hostname,
  portText,
  portValid,
  canConnect,
  autoFocusPassword,
  onPortChange,
  onChangeHost,
  probe,
  password,
  onPasswordChange,
  onSubmit,
  busy,
  error,
}: SignInFormProps) {
  const portId = useId();
  const passwordId = useId();

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!busy && canConnect && password) onSubmit();
  };

  return (
    <form className={styles.form} onSubmit={submit} {...revealRegionProps}>
      <div className={styles.host}>
        <StatusLamp state={PROBE_LAMP[probe]} />
        <span className={styles.name}>{name}</span>
        <Button variant="text" size="sm" onClick={onChangeHost} className={styles.change}>
          Change
        </Button>
        <span className={styles.url}>
          <span className={cx("mono", styles.address)}>
            {protocol}://{hostname}
          </span>
          <label className={styles.port}>
            <span className={styles.colon}>:</span>
            <TextInput
              id={portId}
              mono
              inputMode="numeric"
              autoComplete="off"
              aria-label="Port"
              aria-invalid={!portValid || undefined}
              value={portText}
              onChange={(event) => onPortChange(event.target.value)}
            />
          </label>
        </span>
        <span className={styles.probe} data-state={probe} role="status">
          {probe === "reachable" ? <Icon name="check" size={13} strokeWidth={2.2} /> : null}
          {PROBE_LABEL[probe]}
        </span>
      </div>
      <Field label="Password" htmlFor={passwordId} className={styles.password}>
        <PasswordInput
          id={passwordId}
          name="password"
          autoComplete="current-password"
          autoFocus={autoFocusPassword}
          value={password}
          onChange={(event) => onPasswordChange(event.target.value)}
        />
      </Field>
      {error ? (
        <p className={styles.error} role="alert">
          {error}
        </p>
      ) : null}
      <Button variant="primary" block type="submit" busy={busy} disabled={!password || !canConnect}>
        {busy ? "Connecting" : "Connect"}
      </Button>
    </form>
  );
}
