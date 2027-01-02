"use client";

import { useId, useState, type FormEvent } from "react";

import { renameServer } from "@waypoint/web-core/api";
import { isServerName, SERVER_NAME_RULE } from "@waypoint/web-core/serverName";

import { useFormFailure } from "@/components/errors/useFormFailure";
import { Button } from "@/components/ui/Button";
import { Modal } from "@/components/ui/Dialog";
import { TextInput } from "@/components/ui/Field";
import { SettingsRow, SettingsSection } from "@/components/ui/Settings";
import { signOutServer, useAuth } from "@/lib/auth";
import { useShellData } from "@/lib/shell-data";

import styles from "./ServerSettings.module.css";

// The server on screen: its name, which it keeps itself, and this device's sign-in to it.
export function ServerSettings() {
  const { host, server } = useShellData();
  const { current } = useAuth();
  const [renaming, setRenaming] = useState(false);
  // The list's name follows every check of the server; the read made on arriving does not.
  const name = current?.name ?? server?.name ?? "";
  return (
    <SettingsSection>
      <SettingsRow label="Name" detail={name} onPress={server ? () => setRenaming(true) : undefined} />
      <SettingsRow label="Address" detail={addressOf(host)} mono />
      {server ? <SettingsRow label="Version" detail={server.version} /> : null}
      {current ? <SettingsRow label="Sign out" action onPress={() => signOutServer(current.key)} /> : null}
      {renaming ? <RenameDialog name={name} onClose={() => setRenaming(false)} /> : null}
    </SettingsSection>
  );
}

function addressOf(host: string): string {
  try {
    return new URL(host).host;
  } catch {
    return host;
  }
}

function RenameDialog({ name, onClose }: { name: string; onClose: () => void }) {
  const { host, token, setServer } = useShellData();
  const formId = useId();
  const [text, setText] = useState(name);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const failure = useFormFailure("server-name");

  async function save() {
    if (busy) return;
    const wanted = text.trim();
    if (!isServerName(wanted)) {
      setError(SERVER_NAME_RULE);
      return;
    }
    setBusy(true);
    try {
      setServer(await renameServer(host, token, wanted));
      failure.clear();
      onClose();
    } catch (refused) {
      failure.say(refused, { title: "Couldn't rename the server" });
      setBusy(false);
    }
  }

  const submit = (event: FormEvent) => {
    event.preventDefault();
    void save();
  };

  return (
    <Modal
      open
      title="Server name"
      onClose={onClose}
      footer={
        <>
          <Button variant="text" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" type="submit" form={formId} busy={busy}>
            Save
          </Button>
        </>
      }
    >
      <form id={formId} onSubmit={submit}>
        <TextInput
          aria-label="Name"
          data-autofocus
          autoComplete="off"
          autoCapitalize="none"
          spellCheck={false}
          placeholder="letters, digits, - _ ."
          aria-invalid={error ? true : undefined}
          value={text}
          onChange={(event) => {
            setText(event.target.value);
            setError("");
          }}
        />
        <p className={error ? styles.error : styles.example} role={error ? "alert" : undefined}>
          {error || "e.g. build-box"}
        </p>
      </form>
    </Modal>
  );
}
