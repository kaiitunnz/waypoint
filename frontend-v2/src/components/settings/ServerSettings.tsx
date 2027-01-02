"use client";

import { useState } from "react";

import { renameServer } from "@waypoint/web-core/api";
import { isServerName, SERVER_NAME_RULE } from "@waypoint/web-core/serverName";

import { useFormFailure } from "@/components/errors/useFormFailure";
import { Button } from "@/components/ui/Button";
import { Modal } from "@/components/ui/Dialog";
import { TextInput } from "@/components/ui/Field";
import { SettingsRow, SettingsSection } from "@/components/ui/Settings";
import { signOutServer } from "@/lib/auth";
import { useShellData } from "@/lib/shell-data";

import styles from "./ServerSettings.module.css";

export function ServerSettings() {
  const { host, server, saved } = useShellData();
  const [renaming, setRenaming] = useState(false);
  return (
    <SettingsSection>
      <SettingsRow label="Name" detail={saved.name} onPress={server ? () => setRenaming(true) : undefined} />
      <SettingsRow label="Address" detail={addressOf(host)} mono />
      {server ? <SettingsRow label="Version" detail={server.version} /> : null}
      <SettingsRow label="Sign out" action onPress={() => signOutServer(saved.key)} />
      {renaming ? <RenameDialog name={saved.name} onClose={() => setRenaming(false)} /> : null}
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
  const [text, setText] = useState(name);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const failure = useFormFailure("server-name");

  async function save() {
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

  return (
    <Modal
      open
      title="Server name"
      onClose={onClose}
      onSubmit={busy ? undefined : () => void save()}
      footer={
        <>
          <Button variant="text" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" busy={busy} onClick={() => void save()}>
            Save
          </Button>
        </>
      }
    >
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
    </Modal>
  );
}
