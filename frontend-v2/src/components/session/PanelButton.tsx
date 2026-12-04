import { flushSync } from "react-dom";

import { Icon, type IconName } from "@/components/ui/Icon";
import { IconButton } from "@/components/ui/IconButton";
import { usePointerUI } from "@/lib/layout";

export type SidePanel = "rail" | "pane";

export interface PanelControl {
  open: boolean;
  // Open as a column of the screen: its own top row holds the toggle, so the session header omits it.
  // As a drawer the header's toggle stays, under the drawer's, which sits at the same place.
  inColumn: boolean;
  toggle: () => void;
  // Opens it, and does nothing where it is already open: what a request that arrives later calls.
  show: () => void;
}

const PANELS: Record<SidePanel, { label: string; icon: IconName }> = {
  rail: { label: "Sessions", icon: "panel-left" },
  pane: { label: "Side pane", icon: "panel-right" },
};

export const panelToggle = (panel: SidePanel) => `[data-panel-toggle="${panel}"]`;

interface PanelButtonProps {
  panel: SidePanel;
  control: Pick<PanelControl, "open" | "toggle">;
  disabled?: boolean;
}

// A panel's toggle has one place on the screen, in the session header while the panel is closed and
// in the panel's own top row while it is open, so it never moves as the panel opens and closes.
export function PanelButton({ panel, control, disabled }: PanelButtonProps) {
  const { label, icon } = PANELS[panel];
  const small = usePointerUI();
  return (
    <IconButton
      label={label}
      size={small ? "sm" : "md"}
      aria-pressed={control.open}
      disabled={disabled}
      data-panel-toggle={panel}
      // A drawer focuses its toggle on open.
      data-autofocus=""
      onClick={(event) => {
        const button = event.currentTarget;
        // Safari does not focus a clicked button, and a drawer returns focus to what held it.
        button.focus();
        flushSync(control.toggle);
        // A column swaps this button for its counterpart in the other place; focus goes with it.
        if (!button.isConnected) document.querySelector<HTMLElement>(panelToggle(panel))?.focus();
      }}
    >
      <Icon name={icon} size={small ? 18 : 20} />
    </IconButton>
  );
}
