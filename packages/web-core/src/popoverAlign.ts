export type PopoverAlign = "left" | "right";

// The edge an `auto` alignment takes. `windowRight` is as far right as the panel may reach.
export function popoverAlign(
  anchor: { left: number; width: number },
  panelWidth: number,
  windowRight: number,
): PopoverAlign {
  return anchor.width < panelWidth && anchor.left + panelWidth <= windowRight ? "left" : "right";
}
