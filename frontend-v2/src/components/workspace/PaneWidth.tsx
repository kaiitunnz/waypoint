"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";

import { useResizablePane } from "@waypoint/web-core/hooks/useResizablePane";
import { CONVERSATION_MIN, NAV_RAIL_WIDTH, WORKSPACE_PANE_DEFAULT } from "@waypoint/web-core/layoutRules";
import type { PaneWidthConfig } from "@waypoint/web-core/paneResize";

import styles from "./PaneWidth.module.css";

export const WORKSPACE_PANE: PaneWidthConfig = {
  storageKey: "waypoint-workspace-pane-width",
  defaultWidth: WORKSPACE_PANE_DEFAULT,
  min: 420,
  max: 1400,
  snap: 12,
  edge: "left",
  viewportShare: 0.7,
  // What the window keeps for the nav rail and the conversation's minimum.
  reserve: NAV_RAIL_WIDTH + CONVERSATION_MIN,
};

interface PaneWidthValue {
  rendered: number;
  startDrag: (event: PointerEvent) => void;
  onKeyDown: (event: KeyboardEvent) => void;
}

const PaneWidthContext = createContext<PaneWidthValue | null>(null);

interface PaneWidthProviderProps {
  // The pane shows a wide view (Files or Changes) and takes the width the person set.
  wide: boolean;
  // The width the person has set, undefined while it is the default, once it has settled: not while the
  // seam is dragged, and not as a window too small for it draws the pane narrower.
  onSettled: (chosen: number | undefined) => void;
  children: ReactNode;
}

// Owns the wide pane's width. The drag moves only this subtree and the CSS variable the grid reads,
// so the conversation is not rendered again for every pointer move; the screen hears the width at the end.
export function PaneWidthProvider({ wide, onSettled, children }: PaneWidthProviderProps) {
  const scope = useRef<HTMLDivElement>(null);
  const [dragging, setDragging] = useState(false);
  const measure = useCallback(() => scope.current?.querySelector<HTMLElement>("[data-side-pane]")?.getBoundingClientRect().width, []);
  const pane = useResizablePane(WORKSPACE_PANE, setDragging, measure);
  useEffect(() => {
    if (!dragging) onSettled(pane.width);
  }, [dragging, pane.width, onSettled]);
  const value = useMemo(() => ({ rendered: pane.rendered, startDrag: pane.startDrag, onKeyDown: pane.onKeyDown }), [pane.rendered, pane.startDrag, pane.onKeyDown]);
  const style = wide ? ({ "--pane-width": `${pane.rendered}px` } as CSSProperties) : undefined;
  return (
    <PaneWidthContext.Provider value={value}>
      <div ref={scope} className={styles.scope} style={style} data-resizing={dragging ? "" : undefined}>
        {children}
      </div>
    </PaneWidthContext.Provider>
  );
}

// The seam on the pane's left edge. It renders nothing without a provider.
export function PaneSeam() {
  const width = useContext(PaneWidthContext);
  if (!width) return null;
  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label="Resize side pane"
      aria-valuenow={Math.round(width.rendered)}
      aria-valuemin={WORKSPACE_PANE.min}
      aria-valuemax={WORKSPACE_PANE.max}
      tabIndex={0}
      className={styles.seam}
      onPointerDown={width.startDrag}
      onKeyDown={width.onKeyDown}
    />
  );
}
