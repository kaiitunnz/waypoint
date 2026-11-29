export interface Box {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

export interface TooltipSize {
  width: number;
  height: number;
}

export interface TooltipPlacement {
  left: number;
  top: number;
  width: number;
  // The room on the side it takes; a value that needs more is cut here and nowhere else.
  maxHeight: number;
}

interface PlacementOptions {
  // Clear space kept between the tooltip and every edge of the region.
  margin?: number;
  // Between the tooltip and what it names.
  gap?: number;
  // The side tried first; a tooltip that does not fit there takes the other when it fits, else
  // the side with more room.
  prefer?: "below" | "above";
}

function clamp(value: number, low: number, high: number): number {
  return Math.max(low, Math.min(high, value));
}

// Where a tooltip of `size` goes beside `anchor` inside `region` (the visible part of the page):
// below or above it, flush with the anchor's edge that is nearer the region's edge so that it grows
// toward the centre, and shifted back inside the region where it would still run past an edge.
export function placeTooltip(anchor: Box, size: TooltipSize, region: Box, { margin = 8, gap = 6, prefer = "below" }: PlacementOptions = {}): TooltipPlacement {
  const low = region.left + margin;
  const high = region.right - margin;
  const width = Math.min(size.width, Math.max(0, high - low));
  const fromRight = (anchor.left + anchor.right) / 2 > (region.left + region.right) / 2;
  const left = clamp(fromRight ? anchor.right - width : anchor.left, low, Math.max(low, high - width));

  const below = region.bottom - margin - (anchor.bottom + gap);
  const above = anchor.top - gap - (region.top + margin);
  const fits = (room: number) => size.height <= room;
  const useBelow = prefer === "below" ? fits(below) || (!fits(above) && below >= above) : !fits(above) && (fits(below) || below >= above);
  const room = Math.max(0, useBelow ? below : above);
  const height = Math.min(size.height, room);
  return { left, top: useBelow ? anchor.bottom + gap : anchor.top - gap - height, width, maxHeight: room };
}
