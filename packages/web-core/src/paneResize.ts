export interface PaneWidthConfig {
  storageKey: string;
  defaultWidth: number;
  min: number;
  max: number;
  // A width this close to the default is the default.
  snap: number;
  // The side of the pane its seam is on: "right" for a pane that sits left of the content it
  // yields to, "left" for one on the right. The seam drags the pane wider by moving away from it.
  edge?: "right" | "left";
  // The share of the window a pane may take; half by default.
  viewportShare?: number;
  // Window width, in pixels, a pane leaves to what is around it however wide the share allows.
  reserve?: number;
}

const DEFAULT_VIEWPORT_SHARE = 0.5;

export function clampPaneWidth(width: number, config: PaneWidthConfig, viewport?: number): number {
  const { min, max, viewportShare = DEFAULT_VIEWPORT_SHARE, reserve = 0 } = config;
  const limit = viewport === undefined ? max : Math.min(max, Math.round(viewport * viewportShare), viewport - reserve);
  return Math.max(min, Math.min(width, limit));
}

// Undefined stands for "no preference", which is the default width.
export function snapPaneWidth(width: number, config: PaneWidthConfig, viewport?: number): number | undefined {
  const clamped = clampPaneWidth(width, config, viewport);
  return Math.abs(clamped - config.defaultWidth) <= config.snap ? undefined : clamped;
}

export const PANE_KEY_STEP = 24;

// How far a pane grows when the pointer moves `dx` pixels to the right.
export function paneDragDelta(config: PaneWidthConfig, dx: number): number {
  return config.edge === "left" ? -dx : dx;
}

// How far a key grows the pane: ArrowRight moves a right seam out and a left seam in. Zero for other keys.
export function paneKeyDelta(config: PaneWidthConfig, key: string): number {
  const right = key === "ArrowRight" ? PANE_KEY_STEP : key === "ArrowLeft" ? -PANE_KEY_STEP : 0;
  return config.edge === "left" ? -right : right;
}
