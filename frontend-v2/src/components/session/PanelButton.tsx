import { flushSync } from "react-dom";

import { Icon, type IconName } from "@/components/ui/Icon";
import { IconButton } from "@/components/ui/IconButton";
import { usePointerUI } from "@/lib/layout";

export type SidePanel = "rail" | "pane";

export interface PanelControl {
  open: boolean;
  // Open as a column of the screen, whose top row holds the toggle in place of the header's. A drawer keeps the header's.
  inColumn: boolean;
  toggle: () => void;
  // Opens it, and does nothing where it is already open: what a request that arrives later calls.
  show: () => void;
}

const PANELS: Record<SidePanel, { label: string; icon: IconName }> = {
  rail: { label: "Sessions", icon: "panel-left" },
  pane: { label: "Side pane", icon: "panel-right" },
};

const toggleSelector = (panel: SidePanel) => `[data-panel-toggle="${panel}"]`;

// The panel's toggle where it shows: the header's comes before a drawer's in the document.
export const panelToggle = (panel: SidePanel) => document.querySelector<HTMLElement>(toggleSelector(panel));

export const focusPanelToggle = (panel: SidePanel) => panelToggle(panel)?.focus();

interface PanelButtonProps {
  panel: SidePanel;
  control: Pick<PanelControl, "open" | "toggle" | "inColumn">;
  // In the session header, which a panel open as a column leaves to its own top row.
  inHeader?: boolean;
  disabled?: boolean;
}

export function PanelButton({ panel, control, inHeader, disabled }: PanelButtonProps) {
  const { label, icon } = PANELS[panel];
  const small = usePointerUI();
  if (inHeader && control.inColumn) return null;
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
        if (!button.isConnected) focusPanelToggle(panel);
      }}
    >
      <Icon name={icon} size={small ? 18 : 20} />
    </IconButton>
  );
}
