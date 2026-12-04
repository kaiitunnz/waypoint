"use client";

import { canHold, isHeld } from "@waypoint/web-core/session/contextWatch";
import type { ContextWatchSummary } from "@waypoint/web-core/types";

import { ActionChip } from "@/components/ui/ActionChip";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";

import styles from "./Watch.module.css";
import type { WatchControlsApi } from "./useWatchControls";

interface WatchControlsProps {
  summary: ContextWatchSummary;
  controls: WatchControlsApi;
}

// Hold or release the watch, and stop it. Both surfaces that show a watch carry
// these two chips.
export function WatchControls({ summary, controls }: WatchControlsProps) {
  const held = isHeld(summary);
  const holdBlocked = !held && !canHold(summary);
  const holdDisabled = controls.busy || holdBlocked;

  return (
    <span className={styles.controls}>
      <ActionChip
        aria-disabled={holdDisabled}
        onClick={() => {
          if (!holdDisabled) void (held ? controls.release() : controls.hold());
        }}
      >
        {held ? "Release" : "Hold"}
      </ActionChip>
      <ActionChip
        aria-disabled={controls.busy}
        aria-haspopup="dialog"
        onClick={() => {
          if (!controls.busy) controls.askStop();
        }}
      >
        Stop
      </ActionChip>
    </span>
  );
}

// Rendered by the surface that owns the controls: a popover that opened Stop is
// closed by the first click in the dialog, and would take its own dialog with it.
export function WatchStopDialog({ controls }: { controls: WatchControlsApi }) {
  return (
    <ConfirmDialog
      open={controls.confirming}
      title="Stop watching this session?"
      detail="Its lead stops getting context alerts. Only a lead can start a new watch."
      confirmLabel="Stop watch"
      onConfirm={controls.stop}
      onClose={controls.cancelStop}
    />
  );
}
