"use client";

import { useId, useState, type FormEvent } from "react";

import { addressText, addressUrl } from "@waypoint/web-core/backendAddress";
import { useBackendProbe } from "@waypoint/web-core/hooks/useBackendProbe";
import { describeHost, pageDevice, portForHost } from "@waypoint/web-core/hostPicker";
import { readRecentHosts } from "@waypoint/web-core/recentHosts";

import { ConnectFields } from "@/components/login/ConnectFields";
import { useConnect } from "@/components/login/useConnect";
import { Dialog } from "@/components/ui/Dialog";
import { Field, TextInput } from "@/components/ui/Field";
import { signOutServer } from "@/lib/auth";
import { usePointerUI } from "@/lib/layout";
import { PROBE_LABEL } from "@/lib/probe";

import styles from "./AddServerDialog.module.css";

export interface SignInStart {
  // The address to fill in; "" from "Add server".
  url: string;
  // What the picker called it; "" for a new one.
  name: string;
  // Set for a saved server whose sign-in ran out.
  serverKey?: string;
}

interface AddServerDialogProps {
  start: SignInStart;
  onClose: () => void;
  onConnected: () => void;
}

// The sign-in to another server, over the one in use, which stays as it is until this succeeds.
export function AddServerDialog({ start, onClose, onConnected }: AddServerDialogProps) {
  const pointer = usePointerUI();
  const addressId = useId();
  const [recents] = useState(readRecentHosts);
  const { protocol } = pageDevice();
  const portFor = (hostname: string) => portForHost([hostname], recents);
  const [address, setAddress] = useState(() => (start.url ? addressText(start.url, protocol, portFor) : ""));
  const url = addressUrl(address, protocol, portFor);
  const probe = useBackendProbe(url);
  const { serverKey } = start;
  // Only a saved server's own name is filled in: a tailnet name would rename the server.
  const { fields, connect, abandon, clearErrors } = useConnect(serverKey === undefined ? "" : start.name, onConnected);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (fields.busy || !url || !fields.password) return;
    void connect(url, start.name || describeHost(url, { recents }));
  };
  const remove =
    serverKey === undefined
      ? undefined
      : () => {
          signOutServer(serverKey);
          onClose();
        };

  return (
    <Dialog open onClose={onClose} title={start.name ? `Sign in to ${start.name}` : "Add server"}>
      <form className={styles.form} onSubmit={submit}>
        <div>
          <Field label="Address" htmlFor={addressId}>
            <TextInput
              id={addressId}
              mono
              autoComplete="off"
              placeholder="name, name:port or URL"
              data-autofocus={(pointer && !start.url) || undefined}
              value={address}
              onChange={(event) => {
                setAddress(event.target.value);
                abandon();
                clearErrors();
              }}
            />
          </Field>
          <p className={styles.example}>e.g. https://build-box.tailnet.ts.net:8787</p>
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
        <ConnectFields {...fields} autoFocusPassword={pointer && Boolean(start.url)} canConnect={url !== null} onRemove={remove} />
      </form>
    </Dialog>
  );
}
