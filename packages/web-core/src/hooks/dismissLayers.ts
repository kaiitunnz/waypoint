import type { RefObject } from "react";

let sequence = 0;
const dialogs = new Map<number, RefObject<HTMLElement | null>>();

// A place in the order popovers and dialogs open in.
export function nextLayer(): number {
  return ++sequence;
}

// Records an open dialog; the returned function removes it.
export function registerDialogLayer(layer: number, panel: RefObject<HTMLElement | null>): () => void {
  dialogs.set(layer, panel);
  return () => void dialogs.delete(layer);
}

// Whether a dialog opened after `layer` is still open, which then owns Escape.
export function dialogOpenAbove(layer: number): boolean {
  for (const opened of dialogs.keys()) {
    if (opened > layer) return true;
  }
  return false;
}
