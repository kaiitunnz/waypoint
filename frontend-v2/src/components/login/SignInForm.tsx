"use client";

import { useId, type ComponentProps, type FormEvent } from "react";

import type { ProbeStatus } from "@waypoint/web-core/hooks/useBackendProbe";
import { revealRegionProps } from "@waypoint/web-core/revealField";

import { Button } from "@/components/ui/Button";
import { TextInput } from "@/components/ui/Field";
import { Icon } from "@/components/ui/Icon";
import { StatusLamp, type LampState } from "@/components/ui/StatusLamp";
import { cx } from "@/lib/cx";
import { PROBE_LABEL } from "@/lib/probe";

import { ConnectFields } from "./ConnectFields";

import styles from "./SignInForm.module.css";

interface SignInFormProps {
  name: string;
  protocol: string;
  hostname: string;
  portText: string;
  portValid: boolean;
  onPortChange: (text: string) => void;
  onChangeHost: () => void;
  probe: ProbeStatus;
  fields: ComponentProps<typeof ConnectFields>;
  onSubmit: () => void;
  // Set for a saved server whose sign-in ran out.
  onRemove?: () => void;
}

const PROBE_LAMP: Record<ProbeStatus, LampState> = {
  idle: "unknown",
  checking: "unknown",
  reachable: "online",
  unreachable: "offline",
  "needs-https": "offline",
};

export function SignInForm({
  name,
  protocol,
  hostname,
  portText,
  portValid,
  onPortChange,
  onChangeHost,
  probe,
  fields,
  onSubmit,
  onRemove,
}: SignInFormProps) {
  const portId = useId();

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!fields.busy && fields.canConnect && fields.password) onSubmit();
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
      <ConnectFields {...fields} />
      {onRemove ? (
        <Button variant="text" size="sm" onClick={onRemove}>
          Remove from list
        </Button>
      ) : null}
    </form>
  );
}
