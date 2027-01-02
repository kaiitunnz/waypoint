"use client";

import { useId, useState } from "react";

import { addressText, addressUrl } from "@waypoint/web-core/backendAddress";
import { useBackendProbe } from "@waypoint/web-core/hooks/useBackendProbe";
import { pageDevice, portForHost } from "@waypoint/web-core/hostPicker";
import type { RecentHost } from "@waypoint/web-core/recentHosts";

import { Field, TextInput } from "@/components/ui/Field";
import { FieldError } from "@/components/login/Fields";
import { PROBE_LABEL } from "@/lib/probe";

import styles from "./AddressField.module.css";

// An address field's text and the URL it names, the text filled from `start` where there is one.
export function useAddress(start: string, recents: RecentHost[]) {
  const { protocol } = pageDevice();
  const portFor = (hostname: string) => portForHost([hostname], recents);
  const [address, setAddress] = useState(() => (start ? addressText(start, protocol, portFor) : ""));
  return { address, setAddress, url: addressUrl(address, protocol, portFor) };
}

interface AddressFieldProps {
  address: string;
  url: string | null;
  onChange: (address: string) => void;
  // Why the address was refused, shown in the example's place.
  error?: string;
  autoFocus?: boolean;
}

// A form's server address, with the URL it names and whether that answers.
export function AddressField({ address, url, onChange, error, autoFocus }: AddressFieldProps) {
  const id = useId();
  const probe = useBackendProbe(url);
  return (
    <>
      <div>
        <Field label="Address" htmlFor={id}>
          <TextInput
            id={id}
            mono
            autoComplete="off"
            placeholder="name, name:port or URL"
            data-autofocus={autoFocus || undefined}
            aria-invalid={error ? true : undefined}
            value={address}
            onChange={(event) => onChange(event.target.value)}
          />
        </Field>
        {error ? <FieldError>{error}</FieldError> : <p className={styles.example}>e.g. https://build-box.tailnet.ts.net:8787</p>}
      </div>
      <p className={styles.used} role="status">
        {url ? (
          <>
            <span className="mono">{url}</span>
            <span className={styles.state} data-state={probe}>
              {PROBE_LABEL[probe]}
            </span>
          </>
        ) : null}
      </p>
    </>
  );
}
