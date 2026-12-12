"use client";

import { Icon } from "@/components/ui/Icon";
import { IconButton } from "@/components/ui/IconButton";
import { usePointerUI } from "@/lib/layout";

// A quiet icon button; the brass stays with the form's Launch.
export function NewSessionButton({ onNewSession }: { onNewSession: () => void }) {
  const small = usePointerUI();
  return (
    <IconButton
      label="New session"
      size={small ? "sm" : "md"}
      onClick={(event) => {
        // Safari does not focus a clicked button, and the form returns the focus to what held it.
        event.currentTarget.focus();
        onNewSession();
      }}
    >
      <Icon name="plus" size={small ? 18 : 20} />
    </IconButton>
  );
}
