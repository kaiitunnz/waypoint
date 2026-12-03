"use client";

import { useCallback, useEffect, useState, type KeyboardEvent, type PointerEvent as ReactPointerEvent } from "react";

import { clampPaneWidth, paneDragDelta, paneKeyDelta, snapPaneWidth, type PaneWidthConfig } from "../paneResize";

const viewportWidth = () => (typeof window === "undefined" ? undefined : window.innerWidth);

export interface ResizablePane {
  // Undefined while the width is the default.
  width: number | undefined;
  rendered: number;
  startDrag: (event: ReactPointerEvent) => void;
  onKeyDown: (event: KeyboardEvent) => void;
}

// `measure` reads the pane's width as laid out. A pane a narrow window squeezes is narrower than its
// stored width, and a drag or key step then starts from what the person sees.
export function useResizablePane(
  config: PaneWidthConfig,
  onDragChange?: (dragging: boolean) => void,
  measure?: () => number | undefined,
): ResizablePane {
  const [width, setWidth] = useState<number | undefined>(() => {
    if (typeof window === "undefined") return undefined;
    const stored = Number(window.localStorage.getItem(config.storageKey));
    return Number.isFinite(stored) && stored > 0 ? clampPaneWidth(stored, config, viewportWidth()) : undefined;
  });

  useEffect(() => {
    if (typeof window === "undefined") return;
    if (width === undefined) {
      window.localStorage.removeItem(config.storageKey);
    } else {
      window.localStorage.setItem(config.storageKey, String(width));
    }
  }, [width, config]);

  const base = useCallback(() => measure?.() ?? width ?? config.defaultWidth, [measure, width, config.defaultWidth]);

  const startDrag = useCallback(
    (event: ReactPointerEvent) => {
      event.preventDefault();
      const startX = event.clientX;
      const startWidth = base();
      const onMove = (move: PointerEvent) =>
        setWidth(snapPaneWidth(startWidth + paneDragDelta(config, move.clientX - startX), config, viewportWidth()));
      const onUp = () => {
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
        onDragChange?.(false);
      };
      onDragChange?.(true);
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
    },
    [base, config, onDragChange],
  );

  const onKeyDown = useCallback(
    (event: KeyboardEvent) => {
      const step = paneKeyDelta(config, event.key);
      if (!step) return;
      event.preventDefault();
      setWidth(snapPaneWidth(base() + step, config, viewportWidth()));
    },
    [base, config],
  );

  return { width, rendered: width ?? config.defaultWidth, startDrag, onKeyDown };
}
