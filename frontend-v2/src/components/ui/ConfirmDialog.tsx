"use client";

import { useEffect, useRef, useState, type ReactNode, type RefObject } from "react";

import { isAuthError } from "@waypoint/web-core/api";
import { ConnectCancelled, errorSentence, refusalKind, titledSentence } from "@waypoint/web-core/errors";

import { Button } from "./Button";
import { Modal } from "./Dialog";
import { useToast } from "./Toast";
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
  // Under the sentence, such as the address that did not answer.
  note?: ReactNode;
}

interface ConfirmDialogProps {
  open: boolean;
  title: string;
  detail: string;
  // Under the question's sentence, such as what confirming will cost.
  note?: ReactNode;
  confirmLabel: string;
  busyLabel?: string;
  // Red unless the confirmation is of an ordinary action.
  tone?: "danger" | "primary";
  // Resolving to false leaves the dialog as it is, as for a refused action. Where it throws, the dialog
  // says why and stays, with Try again unless the server refused.
  onConfirm: () => void | boolean | Promise<void | boolean>;
  // What cannot be done, where `onConfirm` throws; worded from `confirmLabel` by default.
  failureTitle?: string;
  onClose: () => void;
  // Takes the place of the question.
  refusal?: Refusal;
  returnFocus?: RefObject<HTMLElement | null>;
}

export function ConfirmDialog({
  open,
  title,
  detail,
  note,
  confirmLabel,
  busyLabel,
  tone = "danger",
  onConfirm,
  onClose,
  failureTitle,
  refusal,
  returnFocus,
}: ConfirmDialogProps) {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<{ title: string; detail: string; again: boolean } | null>(null);
  const [wasOpen, setWasOpen] = useState(open);
  if (wasOpen !== open) {
    setWasOpen(open);
    setBusy(false);
    setFailed(null);
  }
  const { toast } = useToast();
  const main = useRef<HTMLButtonElement>(null);
  // Counts the times the question was closed, so a late result is never said in a newer one.
  const closings = useRef(0);
  useEffect(() => {
    if (!open) return;
    return () => {
      closings.current += 1;
    };
  }, [open]);

  async function confirm() {
    if (busy) return;
    const asked = closings.current;
    setBusy(true);
    let stays = false;
    try {
      stays = (await onConfirm()) === false;
    } catch (error) {
      if (!isAuthError(error) && !(error instanceof ConnectCancelled)) {
        const title = failureTitle ?? `Couldn't ${confirmLabel.toLowerCase()}`;
        const detail = errorSentence(error, title);
        if (closings.current !== asked) toast({ message: titledSentence(title, detail), tone: "error" });
        else {
          setFailed({ title, detail, again: refusalKind(error) === null });
          stays = true;
        }
      }
    }
    if (closings.current !== asked) return;
    setBusy(false);
    if (!stays) onClose();
  }

  // A refusal the caller gives, else what went wrong with the confirmed action.
  const said = refusal ?? failed;
  const refused = said !== null && said !== undefined;
  const wayOut = refusal ? refusal.action?.label : failed?.again ? "Try again" : undefined;

  useEffect(() => {
    if (open && refused) main.current?.focus({ preventScroll: true });
  }, [open, refused]);

  const retries = refusal ? false : (failed?.again ?? true);
  const submit = refusal?.action?.onSelect ?? (retries ? () => void confirm() : onClose);

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={said?.title ?? title}
      returnFocus={returnFocus}
      onSubmit={busy ? undefined : submit}
      footer={
        said ? (
          <>
            {wayOut ? (
              <Button key="close" variant="text" onClick={onClose}>
                Close
              </Button>
            ) : null}
            <Button key="way-out" ref={main} variant={wayOut ? "primary" : "secondary"} busy={busy} focusRing data-autofocus="" onClick={submit}>
              {wayOut ?? "Close"}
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
      <p className={styles.sentence}>{said?.detail ?? detail}</p>
      {said ? (refusal?.note ?? null) : note}
      {/* There before a refusal, so assistive tech is watching when one arrives. */}
      <span className={styles.live} aria-live="assertive">
        <VisuallyHidden>{said ? `${said.title}. ${said.detail}` : ""}</VisuallyHidden>
      </span>
    </Modal>
  );
}
