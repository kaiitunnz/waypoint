"use client";

import { useState, type RefObject } from "react";

import { Button } from "./Button";
import { Dialog } from "./Dialog";

interface ConfirmDialogProps {
  open: boolean;
  title: string;
  detail: string;
  confirmLabel: string;
  // Red unless the confirmation is of an ordinary action.
  tone?: "danger" | "primary";
  onConfirm: () => void | Promise<void>;
  onClose: () => void;
  returnFocus?: RefObject<HTMLElement | null>;
}

export function ConfirmDialog({ open, title, detail, confirmLabel, tone = "danger", onConfirm, onClose, returnFocus }: ConfirmDialogProps) {
  const [busy, setBusy] = useState(false);

  async function confirm() {
    if (busy) return;
    setBusy(true);
    try {
      await onConfirm();
    } finally {
      setBusy(false);
      onClose();
    }
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={title}
      returnFocus={returnFocus}
      onSubmit={busy ? undefined : () => void confirm()}
      footer={
        <>
          <Button variant="text" onClick={onClose}>
            Cancel
          </Button>
          {/* Focused on open, so Enter and Space confirm; it rings so the cue shows however it opened. */}
          <Button variant={tone} busy={busy} focusRing data-autofocus="" onClick={() => void confirm()}>
            {confirmLabel}
          </Button>
        </>
      }
    >
      <p>{detail}</p>
    </Dialog>
  );
}
