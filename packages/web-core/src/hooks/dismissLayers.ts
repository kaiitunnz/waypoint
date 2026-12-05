let sequence = 0;
const dialogs = new Set<number>();

// A place in the order popovers and dialogs open in.
export function nextLayer(): number {
  return ++sequence;
}

export function openDialogLayer(): () => void {
  const layer = nextLayer();
  dialogs.add(layer);
  return () => void dialogs.delete(layer);
}

// Whether a dialog opened after `layer` is still open, which then owns Escape.
export function dialogOpenAbove(layer: number): boolean {
  for (const opened of dialogs) {
    if (opened > layer) return true;
  }
  return false;
}
