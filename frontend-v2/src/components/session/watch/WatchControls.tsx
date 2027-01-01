"use client";

import type { RefObject } from "react";

import { holdAction } from "@waypoint/web-core/session/contextWatch";
import type { ContextWatchSummary } from "@waypoint/web-core/types";

import { ActionChip } from "@/components/ui/ActionChip";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";

import styles from "./Watch.module.css";
import type { WatchControlsApi } from "./useWatchControls";

interface WatchControlsProps {
  summary: ContextWatchSummary;
  controls: WatchControlsApi;
}

export function WatchControls({ summary, controls }: WatchControlsProps) {
  const hold = holdAction(summary);
  const holdDisabled = controls.busy || hold.disabled;

  return (
    <span className={styles.controls}>
      <ActionChip
        aria-label={`${hold.label} context watch`}
        aria-disabled={holdDisabled}
        onClick={() => {
          if (!holdDisabled) void (hold.action === "release" ? controls.release() : controls.hold());
        }}
      >
        {hold.label}
      </ActionChip>
      <ActionChip
        aria-label="Stop context watch"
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
export function WatchStopDialog({ controls, returnFocus }: { controls: WatchControlsApi; returnFocus: RefObject<HTMLElement | null> }) {
  return (
    <ConfirmDialog
      open={controls.confirming}
      title="Stop watching this session?"
      detail="Its lead stops getting context alerts."
      confirmLabel="Stop watch"
      failureTitle="Couldn't stop the watch"
      onConfirm={controls.stop}
      onClose={controls.cancelStop}
      returnFocus={returnFocus}
    />
  );
}
