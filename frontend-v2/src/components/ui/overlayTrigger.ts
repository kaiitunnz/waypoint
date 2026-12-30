import type { MouseEvent } from "react";

import { isPlainPrimaryClick } from "@waypoint/web-core/keyboard";

// For an element that opens a lazy overlay: a press leaves the focus, and so the on-screen keyboard, where
// it is, and starts fetching the overlay's code.
export function overlayTriggerProps(load: () => Promise<unknown>) {
  return {
    onMouseDown: (event: MouseEvent) => {
      if (event.button === 0) event.preventDefault();
    },
    onPointerDown: () => void load().catch(() => {}),
  };
}

// For a link that a plain click opens in place; any other click follows it.
export function inPlaceLinkProps(trigger: ReturnType<typeof overlayTriggerProps>, open: () => void) {
  return {
    ...trigger,
    "aria-haspopup": "dialog" as const,
    onClick: (event: MouseEvent) => {
      if (!isPlainPrimaryClick(event)) return;
      event.preventDefault();
      open();
    },
  };
}
