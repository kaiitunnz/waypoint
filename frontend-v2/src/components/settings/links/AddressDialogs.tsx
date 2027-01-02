"use client";

import { useEffect, useId, useRef, useState } from "react";

import { unreachedSentence, type UnreachedAddress } from "@waypoint/web-core/links";

import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { Field, FieldError, TailInput } from "@/components/ui/Field";
import { RefusalDialog } from "@/components/ui/RefusalDialog";
import { usePointerUI } from "@/lib/layout";

import styles from "./LinkDialogs.module.css";

interface UnreachableDialogProps {
  unreached: UnreachedAddress;
  // The server that calls, and the one it does not reach.
  caller: string;
  reached: string;
  onChange: () => void;
  onClose: () => void;
}

export function UnreachableDialog({ unreached, caller, reached, onChange, onClose }: UnreachableDialogProps) {
  return (
    <RefusalDialog
      refusal={{
        title: `Can’t reach ${reached}`,
        detail: unreachedSentence(unreached.error, caller, reached),
        note: <p className={styles.attempted}>{unreached.address}</p>,
        action: { label: "Change address", onSelect: onChange },
      }}
      onClose={onClose}
    />
  );
}

interface AddressFieldProps {
  caller: string;
  reached: string;
  value: string;
  onChange: (value: string) => void;
  // Why the address did not work, said at the field.
  error?: string | null;
  autoFocus?: boolean;
}

// Where one server calls the other, which only the calling server keeps.
export function LinkAddressField({ caller, reached, value, onChange, error, autoFocus }: AddressFieldProps) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  // From an effect: a dialog closing in the same commit returns the focus to its opener in one,
  // after the `autoFocus` attribute has acted.
  useEffect(() => {
    if (autoFocus) input.current?.focus();
  }, [autoFocus]);
  return (
    <Field label={`Address ${caller} uses for ${reached}`} htmlFor={id}>
      <TailInput
        ref={input}
        id={id}
        mono
        type="url"
        autoComplete="off"
        data-autofocus={autoFocus || undefined}
        aria-invalid={error ? true : undefined}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
      {error ? <FieldError>{error}</FieldError> : null}
    </Field>
  );
}

interface AddressDialogProps {
  caller: string;
  reached: string;
  start: string;
  // Resolves to what is wrong with the address, or to null once it is saved.
  onSave: (address: string) => Promise<string | null>;
  onClose: () => void;
}

export function AddressDialog({ caller, reached, start, onSave, onClose }: AddressDialogProps) {
  const pointer = usePointerUI();
  const [address, setAddress] = useState(start);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const wanted = address.trim();

  async function save() {
    if (busy || !wanted) return;
    setBusy(true);
    setError(null);
    try {
      const wrong = await onSave(wanted);
      if (wrong === null) onClose();
      else setError(wrong);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      open
      onClose={onClose}
      title={`Address for ${reached}`}
      size="lg"
      onSubmit={busy || !wanted ? undefined : () => void save()}
      footer={
        <>
          <Button variant="text" className={styles.cancel} onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" className={styles.main} busy={busy} disabled={!wanted} onClick={() => void save()}>
            {busy ? "Saving" : "Save address"}
          </Button>
        </>
      }
    >
      <div className={styles.repair}>
        <LinkAddressField
          caller={caller}
          reached={reached}
          value={address}
          error={error}
          autoFocus={pointer}
          onChange={(next) => {
            setAddress(next);
            setError(null);
          }}
        />
      </div>
    </Dialog>
  );
}
