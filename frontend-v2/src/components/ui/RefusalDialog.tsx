import { ConfirmDialog, type Refusal } from "./ConfirmDialog";

// The dialog of something refused that no confirmation asked for: the reason and the way out.
export function RefusalDialog({ refusal, onClose }: { refusal: Refusal; onClose: () => void }) {
  const chosen = refusal.action;
  return (
    <ConfirmDialog
      open
      title=""
      detail=""
      confirmLabel=""
      onConfirm={() => undefined}
      onClose={onClose}
      refusal={{
        ...refusal,
        action: chosen && {
          label: chosen.label,
          onSelect: () => {
            onClose();
            chosen.onSelect();
          },
        },
      }}
    />
  );
}
