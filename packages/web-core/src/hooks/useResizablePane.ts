"use client";

import { useCallback, useState, useSyncExternalStore, type KeyboardEvent, type PointerEvent as ReactPointerEvent } from "react";

import { paneDragDelta, paneKeyDelta, readPaneWidth, renderedPaneWidth, snapPaneWidth, writePaneWidth, type PaneWidthConfig } from "../paneResize";

const subscribeToResize = (notify: () => void) => {
  window.addEventListener("resize", notify);
  return () => window.removeEventListener("resize", notify);
};

export interface ResizablePane {
  // The width the person chose, undefined while it is the default.
  width: number | undefined;
  // The width the pane is drawn at.
  rendered: number;
  startDrag: (event: ReactPointerEvent) => void;
  onKeyDown: (event: KeyboardEvent) => void;
}

// `measure` reads the pane's width as laid out. A pane a narrow window squeezes is narrower than its
// stored width, and a drag or key step then starts from what the person sees. Only a drag or a key
// changes the stored width; a window too small for it draws the pane narrower and leaves it.
export function useResizablePane(
  config: PaneWidthConfig,
  onDragChange?: (dragging: boolean) => void,
  measure?: () => number | undefined,
): ResizablePane {
  const [width, setWidth] = useState<number | undefined>(() => (typeof window === "undefined" ? undefined : readPaneWidth(window.localStorage, config)));
  // Read as the width drawn, not the window's, so only a resize that moves the pane draws again.
  const rendered = useSyncExternalStore(
    subscribeToResize,
    () => renderedPaneWidth(width, config, window.innerWidth),
    () => renderedPaneWidth(width, config),
  );

  const choose = useCallback(
    (next: number | undefined) => {
      setWidth(next);
      writePaneWidth(window.localStorage, config, next);
    },
    [config],
  );

  const startDrag = useCallback(
    (event: ReactPointerEvent) => {
      event.preventDefault();
      const startX = event.clientX;
      const startWidth = measure?.() ?? rendered;
      const onMove = (move: PointerEvent) => choose(snapPaneWidth(startWidth + paneDragDelta(config, move.clientX - startX), config, window.innerWidth));
      const onUp = () => {
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
        onDragChange?.(false);
      };
      onDragChange?.(true);
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
    },
    [measure, rendered, config, choose, onDragChange],
  );

  const onKeyDown = useCallback(
    (event: KeyboardEvent) => {
      const step = paneKeyDelta(config, event.key);
      if (!step) return;
      event.preventDefault();
      choose(snapPaneWidth((measure?.() ?? rendered) + step, config, window.innerWidth));
    },
    [measure, rendered, config, choose],
  );

  return { width, rendered, startDrag, onKeyDown };
}
