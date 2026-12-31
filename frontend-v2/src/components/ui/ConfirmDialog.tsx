"use client";

import { useEffect, useRef, useState, type RefObject } from "react";

import { Button } from "./Button";
import { Modal } from "./Dialog";
import { VisuallyHidden } from "./VisuallyHidden";
import styles from "./ConfirmDialog.module.css";

// What a confirmation shows once its action has been refused.
export interface Refusal {
  // What cannot be done.
  title: string;
  // One sentence: the reason and the way out.
  detail: string;
  // Takes the person there, where there is one place to go.
  action?: { label: string; onSelect: () => void };
}

interface ConfirmDialogProps {
  open: boolean;
  title: string;
  detail: string;
  confirmLabel: string;
  busyLabel?: string;
  // Red unless the confirmation is of an ordinary action.
  tone?: "danger" | "primary";
  // Resolving to false leaves the dialog as it is, as for a refused action.
  onConfirm: () => void | boolean | Promise<void | boolean>;
  onClose: () => void;
  // Takes the place of the question.
  refusal?: Refusal;
  returnFocus?: RefObject<HTMLElement | null>;
}

export function ConfirmDialog({
  open,
  title,
  detail,
  confirmLabel,
  busyLabel,
  tone = "danger",
  onConfirm,
  onClose,
  refusal,
  returnFocus,
}: ConfirmDialogProps) {
  const [busy, setBusy] = useState(false);
  const main = useRef<HTMLButtonElement>(null);
  const refused = refusal !== undefined;
  const action = refusal?.action;

  useEffect(() => {
    if (open && refused) main.current?.focus({ preventScroll: true });
  }, [open, refused]);

  async function confirm() {
    if (busy) return;
    setBusy(true);
    let stays = false;
    try {
      stays = (await onConfirm()) === false;
    } finally {
      setBusy(false);
      if (!stays) onClose();
    }
  }

  const submit = refused ? (action?.onSelect ?? onClose) : () => void confirm();

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={refusal?.title ?? title}
      returnFocus={returnFocus}
      onSubmit={busy ? undefined : submit}
      footer={
        refusal ? (
          <>
            {action ? (
              <Button key="close" variant="text" onClick={onClose}>
                Close
              </Button>
            ) : null}
            <Button key="way-out" ref={main} variant={action ? "primary" : "secondary"} focusRing data-autofocus="" onClick={submit}>
              {action?.label ?? "Close"}
            </Button>
          </>
        ) : (
          <>
            <Button key="cancel" variant="text" onClick={onClose}>
              Cancel
            </Button>
            {/* Focused on open, so Enter and Space confirm; it rings so the cue shows however it opened. */}
            <Button key="confirm" variant={tone} busy={busy} focusRing data-autofocus="" onClick={() => void confirm()}>
              {(busy && busyLabel) || confirmLabel}
            </Button>
          </>
        )
      }
    >
      <p className={styles.sentence}>{refusal?.detail ?? detail}</p>
      {/* There before a refusal, so assistive tech is watching when one arrives. */}
      <span className={styles.live} aria-live="assertive">
        <VisuallyHidden>{refusal ? `${refusal.title}. ${refusal.detail}` : ""}</VisuallyHidden>
      </span>
    </Modal>
  );
}
