export interface PaneWidthConfig {
  storageKey: string;
  defaultWidth: number;
  min: number;
  max: number;
  // A width this close to the default is the default.
  snap: number;
  // The pane edge that carries the seam: "right" for a pane left of its content (the default), "left"
  // for a pane on the right, which grows as the pointer moves left.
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

// The width a person chose, as stored: undefined where nothing usable is stored.
export function readPaneWidth(storage: Pick<Storage, "getItem">, config: PaneWidthConfig): number | undefined {
  const stored = Number(storage.getItem(config.storageKey));
  return Number.isFinite(stored) && stored > 0 ? stored : undefined;
}

// Keeps a width the person chose, or forgets it for the default.
export function writePaneWidth(storage: Pick<Storage, "setItem" | "removeItem">, config: PaneWidthConfig, width: number | undefined): void {
  if (width === undefined) storage.removeItem(config.storageKey);
  else storage.setItem(config.storageKey, String(width));
}

// The width a pane is drawn at: the default, or the chosen width held to what the window allows. A window too
// small for the choice draws the pane narrower and leaves the choice as it was.
export function renderedPaneWidth(chosen: number | undefined, config: PaneWidthConfig, viewport?: number): number {
  return chosen === undefined ? config.defaultWidth : clampPaneWidth(chosen, config, viewport);
}

// Undefined stands for "no preference", which is the default width.
export function snapPaneWidth(width: number, config: PaneWidthConfig, viewport?: number): number | undefined {
  const clamped = clampPaneWidth(width, config, viewport);
  return Math.abs(clamped - config.defaultWidth) <= config.snap ? undefined : clamped;
}

const PANE_KEY_STEP = 24;

// How far a pane grows when the pointer moves `dx` pixels to the right.
export function paneDragDelta(config: PaneWidthConfig, dx: number): number {
  return config.edge === "left" ? -dx : dx;
}

// How far a key grows the pane: ArrowRight moves a right seam out and a left seam in. Zero for other keys.
export function paneKeyDelta(config: PaneWidthConfig, key: string): number {
  const right = key === "ArrowRight" ? PANE_KEY_STEP : key === "ArrowLeft" ? -PANE_KEY_STEP : 0;
  return config.edge === "left" ? -right : right;
}
