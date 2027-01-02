"use client";

import { useEffect, useState, type FormEvent } from "react";

import { isAuthError } from "@waypoint/web-core/api";
import { sameOrigin } from "@waypoint/web-core/backendAddress";
import { errorSentence, refusalKind, titledSentence } from "@waypoint/web-core/errors";
import { readRecentHosts } from "@waypoint/web-core/recentHosts";
import { revealRegionProps } from "@waypoint/web-core/revealField";
import { editServer, type ServerEdit } from "@waypoint/web-core/serverEdit";
import { isServerName, SERVER_NAME_RULE } from "@waypoint/web-core/serverName";
import type { SavedServer } from "@waypoint/web-core/servers";

import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { useToast } from "@/components/ui/Toast";
import { usePointerUI } from "@/lib/layout";
import { unreachableSentence } from "@/lib/probe";
import { useAttempt } from "@/lib/useAttempt";
import { RENAME_FAILED, useGiveServerName } from "@/lib/useGiveServerName";
import { useLatestCallback } from "@/lib/useLatestCallback";

import { AddressField, useAddress } from "./AddressField";
import styles from "./ServerForm.module.css";
import { NameField, PasswordField } from "./ServerFields";

interface EditServerDialogProps {
  server: SavedServer;
  // The field a pointer client starts in.
  focus?: "address" | "name";
  onClose: () => void;
}

interface Errors {
  address?: string;
  name?: string;
  password?: string;
}

// A saved server's address and name. A new address is taken with the password unless it answers
// the server's id and takes the saved sign-in.
export function EditServerDialog({ server, focus = "address", onClose }: EditServerDialogProps) {
  const pointer = usePointerUI();
  const { toast, dismiss } = useToast();
  const giveName = useGiveServerName();
  // What the form was filled from, which a change is measured against.
  const [opened] = useState(server);
  const [recents] = useState(readRecentHosts);
  const { address, setAddress, url } = useAddress(opened.url, recents);
  const [name, setName] = useState(opened.name);
  // Null until the address has to be taken with its password.
  const [password, setPassword] = useState<string | null>(null);
  const [errors, setErrors] = useState<Errors>({});
  const { busy, start, abandon, finish } = useAttempt();
  const retry = useLatestCallback(() => void save());
  // The notice's Retry sends this form's input, so it leaves with the form.
  useEffect(() => () => dismiss("edit-server"), [dismiss]);

  function sayFailed(message: string, again: boolean) {
    toast({ key: "edit-server", tone: "error", message, action: again ? { label: "Retry", onSelect: retry } : undefined });
  }

  function say(result: ServerEdit, at: string) {
    switch (result.kind) {
      case "saved":
        onClose();
        break;
      case "password":
        setPassword("");
        break;
      case "other-server":
        setErrors({ address: `${result.name ?? "Another server"} answers there, not ${opened.name}.` });
        break;
      case "unreachable":
        if (result.moving) sayFailed(unreachableSentence(at), false);
        else sayFailed(`${opened.name} did not answer. The name is unchanged.`, true);
        break;
      case "failed":
        // A refused sign-in leaves the server's row asking for a new one.
        if (isAuthError(result.error)) onClose();
        else if (result.field === "password") setErrors({ password: errorSentence(result.error, "Login failed") });
        else if (refusalKind(result.error)) setErrors({ name: errorSentence(result.error, RENAME_FAILED) });
        else sayFailed(titledSentence(RENAME_FAILED, errorSentence(result.error, RENAME_FAILED)), true);
    }
  }

  async function save() {
    if (busy || !url || password === "") return;
    const wanted = name.trim();
    const renaming = wanted !== opened.name;
    if (renaming && !isServerName(wanted)) {
      setErrors({ name: SERVER_NAME_RULE });
      return;
    }
    setErrors({});
    dismiss("edit-server");
    const left = start();
    const change = { url: sameOrigin(url, opened.url) ? "" : url, name: renaming ? wanted : "", password: password ?? "" };
    const result = await editServer(opened.key, change, left);
    // The address is saved, so the name goes to it whether or not the form is still there.
    if (result.kind === "saved" && result.unnamed) void giveName(result.unnamed.url, result.unnamed.token, wanted);
    if (left.aborted) return;
    finish(left);
    say(result, url);
  }

  const submit = (event: FormEvent) => {
    event.preventDefault();
    void save();
  };

  return (
    <Dialog open onClose={onClose} title={`Edit ${opened.name}`}>
      <form className={styles.form} onSubmit={submit} {...revealRegionProps}>
        <AddressField
          address={address}
          url={url}
          error={errors.address}
          autoFocus={pointer && focus === "address"}
          onChange={(text) => {
            setAddress(text);
            abandon();
            setPassword(null);
            setErrors({});
          }}
        />
        <NameField
          value={name}
          error={errors.name ?? ""}
          autoFocus={pointer && focus === "name"}
          onChange={(text) => {
            setName(text);
            setErrors({});
          }}
        />
        {password === null ? null : (
          <div>
            <p className={styles.ask}>Enter the password for this address.</p>
            <PasswordField
              value={password}
              error={errors.password ?? ""}
              autoFocus={pointer}
              onChange={(text) => {
                setPassword(text);
                setErrors({});
              }}
            />
          </div>
        )}
        <Button variant="primary" block type="submit" busy={busy} disabled={!url || password === ""}>
          {busy ? "Saving" : "Save"}
        </Button>
      </form>
    </Dialog>
  );
}
