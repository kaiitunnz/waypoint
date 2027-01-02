"use client";

import { useState } from "react";

import { NEEDS_HTTPS_SENTENCE } from "@waypoint/web-core/backendAddress";

import { Button } from "@/components/ui/Button";
import { Modal } from "@/components/ui/Dialog";

interface ServerDownDialogProps {
  name: string;
  needsHttps: boolean;
  // Asks the server again, and answers whether the dialog has done its work.
  onRetry: () => Promise<boolean>;
  onClose: () => void;
}

// Why a saved server cannot be switched to.
export function ServerDownDialog({ name, needsHttps, onRetry, onClose }: ServerDownDialogProps) {
  const [busy, setBusy] = useState(false);

  async function retry() {
    setBusy(true);
    const done = await onRetry();
    if (!done) setBusy(false);
  }

  return (
    <Modal
      open
      title={`Can't connect to ${name}`}
      onClose={onClose}
      onSubmit={needsHttps || busy ? undefined : () => void retry()}
      footer={
        <>
          <Button variant="text" onClick={onClose}>
            Close
          </Button>
          {needsHttps ? null : (
            <Button variant="primary" busy={busy} onClick={() => void retry()}>
              Retry
            </Button>
          )}
        </>
      }
    >
      <p>{needsHttps ? NEEDS_HTTPS_SENTENCE : `${name} did not answer.`}</p>
    </Modal>
  );
}
