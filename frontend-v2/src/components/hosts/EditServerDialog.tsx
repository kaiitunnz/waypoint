"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";

import { isAuthError, isNoAnswer } from "@waypoint/web-core/api";
import { sameOrigin } from "@waypoint/web-core/backendAddress";
import { errorSentence } from "@waypoint/web-core/errors";
import { readRecentHosts } from "@waypoint/web-core/recentHosts";
import { revealRegionProps } from "@waypoint/web-core/revealField";
import { editServer } from "@waypoint/web-core/serverEdit";
import { isServerName, SERVER_NAME_RULE } from "@waypoint/web-core/serverName";
import { serverStore, type SavedServer } from "@waypoint/web-core/servers";

import { NameField, PasswordField } from "@/components/login/Fields";
import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { useToast } from "@/components/ui/Toast";
import { usePointerUI } from "@/lib/layout";
import { unreachableSentence } from "@/lib/probe";
import { useGiveServerName } from "@/lib/useGiveServerName";

import { AddressField, useAddress } from "./AddressField";
import styles from "./ServerForm.module.css";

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

// A saved server's address and name. The password is asked where the saved sign-in does not hold
// at a new address.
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
  const [busy, setBusy] = useState(false);
  const attempt = useRef<AbortController | null>(null);
  useEffect(() => () => attempt.current?.abort(), []);
  // The notice's Retry sends this form's input, so it leaves with the form.
  useEffect(() => () => dismiss("edit-server"), [dismiss]);

  function sayUnanswered(at: string) {
    const moving = !sameOrigin(at, opened.url);
    toast({
      key: "edit-server",
      tone: "error",
      message: moving ? unreachableSentence(at) : `${opened.name} did not answer. The name is unchanged.`,
      action: moving ? undefined : { label: "Retry", onSelect: () => void save() },
    });
  }

  async function save() {
    if (busy || !url || password === "") return;
    const wanted = name.trim();
    const changed = wanted === opened.name ? "" : wanted;
    if (changed && !isServerName(changed)) {
      setErrors({ name: SERVER_NAME_RULE });
      return;
    }
    setErrors({});
    setBusy(true);
    dismiss("edit-server");
    const leaving = new AbortController();
    attempt.current = leaving;
    try {
      const result = await editServer(opened.key, { url, name: changed, password: password ?? "" }, leaving.signal);
      // The address is saved, so the name goes to it whether or not the form is still there.
      if (result.kind === "saved" && result.unnamed) {
        const { url: at, token } = result.unnamed;
        void giveName(at, token, changed, (info) => serverStore.identify(token, info));
      }
      if (leaving.signal.aborted) return;
      if (result.kind === "saved") onClose();
      else if (result.kind === "password") setPassword("");
      else if (result.kind === "unreachable") sayUnanswered(url);
      else setErrors({ address: `${result.name ?? "Another server"} answers there, not ${opened.name}.` });
    } catch (failure) {
      if (leaving.signal.aborted) return;
      // A refused sign-in leaves the server's row asking for a new one.
      if (isAuthError(failure)) onClose();
      else if (isNoAnswer(failure)) sayUnanswered(url);
      else if (password === null) setErrors({ name: errorSentence(failure, "Couldn't rename the server") });
      else setErrors({ password: errorSentence(failure, "Login failed") });
    } finally {
      if (!leaving.signal.aborted) setBusy(false);
    }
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
            attempt.current?.abort();
            setBusy(false);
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
