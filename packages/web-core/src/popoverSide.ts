export type PopoverSide = "left" | "right";

// The edge of its anchor a panel lines up with when the choice is left to the widths: a
// panel wider than its anchor takes the left edge and runs right of it where there is
// room, and every other one the right edge. `windowRight` is as far right as it may reach.
export function popoverSide(
  anchor: { left: number; width: number },
  panelWidth: number,
  windowRight: number,
): PopoverSide {
  return anchor.width < panelWidth && anchor.left + panelWidth <= windowRight ? "left" : "right";
}
