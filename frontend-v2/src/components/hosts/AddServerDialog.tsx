"use client";

import { useState, type FormEvent } from "react";

import { describeHost } from "@waypoint/web-core/hostPicker";
import { readRecentHosts } from "@waypoint/web-core/recentHosts";

import { ConnectFields } from "@/components/login/ConnectFields";
import { useConnect } from "@/components/login/useConnect";
import { Dialog } from "@/components/ui/Dialog";
import { signOutServer } from "@/lib/auth";
import { usePointerUI } from "@/lib/layout";

import { AddressField, useAddress } from "./AddressField";
import styles from "./ServerForm.module.css";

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
  // Keeps the server in use on screen after signing in, for a form that only needs the sign-in.
  stay?: boolean;
}

// The sign-in to another server, over the one in use, which stays as it is until this succeeds.
export function AddServerDialog({ start, onClose, onConnected, stay }: AddServerDialogProps) {
  const pointer = usePointerUI();
  const [recents] = useState(readRecentHosts);
  const { address, setAddress, url } = useAddress(start.url, recents);
  const { serverKey } = start;
  // Only a saved server's own name is filled in: a tailnet name would rename the server.
  const { fields, connect, abandon, clearErrors } = useConnect(serverKey === undefined ? "" : start.name, onConnected, { stay });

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
        <AddressField
          address={address}
          url={url}
          autoFocus={pointer && !start.url}
          onChange={(text) => {
            setAddress(text);
            abandon();
            clearErrors();
          }}
        />
        <ConnectFields {...fields} autoFocusPassword={pointer && Boolean(start.url)} canConnect={url !== null} onRemove={remove} />
      </form>
    </Dialog>
  );
}
