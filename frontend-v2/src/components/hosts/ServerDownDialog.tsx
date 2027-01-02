"use client";

import { useState } from "react";

import { NEEDS_HTTPS_SENTENCE } from "@waypoint/web-core/backendAddress";
import type { ServerChecks } from "@waypoint/web-core/hooks/useServerChecks";
import type { SavedServer } from "@waypoint/web-core/servers";

import { Button } from "@/components/ui/Button";
import { Modal } from "@/components/ui/Dialog";
import { useMountedRef } from "@/lib/useMountedRef";

interface ServerDownDialogProps {
  name: string;
  needsHttps: boolean;
  // Asks the server again, and answers whether it can be reached now.
  onRetry: () => Promise<boolean>;
  // Runs where a retry reached it and the dialog is still open.
  onReached: () => void;
  onEdit: () => void;
  onClose: () => void;
}

// What the dialog says of one server, and does for it.
export type ServerDown = Omit<ServerDownDialogProps, "onClose">;

export function serverDown(
  server: SavedServer,
  { reach, recheck }: ServerChecks,
  { onReached, onEdit }: Pick<ServerDown, "onReached" | "onEdit">,
): ServerDown {
  return {
    name: server.name,
    needsHttps: reach.get(server.url) === "needs-https",
    onRetry: async () => (await recheck(server)) === "reachable",
    onReached,
    onEdit,
  };
}

// Why a saved server cannot be switched to.
export function ServerDownDialog({ name, needsHttps, onRetry, onReached, onEdit, onClose }: ServerDownDialogProps) {
  const [busy, setBusy] = useState(false);
  const mounted = useMountedRef();

  async function retry() {
    setBusy(true);
    const reached = await onRetry();
    if (!mounted.current) return;
    if (reached) onReached();
    else setBusy(false);
  }

  return (
    <Modal
      open
      title={`Can't connect to ${name}`}
      onClose={onClose}
      // Asking again does not help an address the page cannot call, so there Edit takes Enter.
      onSubmit={needsHttps ? onEdit : busy ? undefined : () => void retry()}
      footer={
        <>
          <Button variant="text" onClick={onClose}>
            Close
          </Button>
          <Button variant={needsHttps ? "primary" : "secondary"} onClick={onEdit}>
            Edit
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
