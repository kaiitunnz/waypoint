"use client";

import { RefObject, useEffect, useRef } from "react";

import { dialogOpenAbove, nextLayer } from "./dismissLayers";

// Open popover panels, innermost last.
const openPanels: RefObject<HTMLElement | null>[] = [];

// Closes a popover on an outside mousedown or Escape. The panel is checked
// separately from the wrapper because a portaled panel isn't its descendant, and
// a popover opened from inside this one counts as inside it. A dialog opened over
// the popover answers Escape instead.
export function usePopoverDismiss(
  open: boolean,
  setOpen: (open: boolean) => void,
  wrapRef: RefObject<HTMLElement | null>,
  panelRef: RefObject<HTMLElement | null>,
  triggerRef: RefObject<HTMLElement | null>,
  // `keepOutsideFocus`, for a popover that did not take the focus: Escape leaves it where
  // it is unless it has since moved into the panel. `claimEscape`, for one opened from
  // inside a field: Escape closes it ahead of the field and the dialog around it.
  {
    keepOutsideFocus = false,
    claimEscape = false,
    within,
  }: {
    keepOutsideFocus?: boolean;
    claimEscape?: boolean;
    // Counts as inside, such as a cover that closes the popover on its own click.
    within?: RefObject<HTMLElement | null>;
  } = {},
): void {
  const layer = useRef(0);
  // Its own effect, so re-renders keep the order popovers opened in.
  useEffect(() => {
    if (!open) return;
    layer.current = nextLayer();
    openPanels.push(panelRef);
    return () => {
      openPanels.splice(openPanels.indexOf(panelRef), 1);
    };
  }, [open, panelRef]);

  useEffect(() => {
    if (!open) return;
    function onDocClick(event: MouseEvent) {
      const target = event.target as Node | null;
      if (!target) return;
      if (wrapRef.current?.contains(target) || within?.current?.contains(target)) return;
      const inner = openPanels.slice(openPanels.indexOf(panelRef));
      if (inner.some((panel) => panel.current?.contains(target))) return;
      // Focus returns to the trigger only from inside the panel, so a click
      // on another control keeps its own focus.
      const restoreFocus = panelRef.current?.contains(document.activeElement);
      setOpen(false);
      if (restoreFocus) triggerRef.current?.focus();
    }
    function onKey(event: KeyboardEvent) {
      // Only the innermost open popover answers Escape.
      if (event.key !== "Escape" || openPanels[openPanels.length - 1] !== panelRef) return;
      if (dialogOpenAbove(layer.current)) return;
      if (claimEscape) {
        // Escape that only ends a composition is the field's.
        if (event.isComposing) return;
        event.preventDefault();
        event.stopPropagation();
      }
      const stays = keepOutsideFocus && !panelRef.current?.contains(document.activeElement);
      setOpen(false);
      if (!stays) triggerRef.current?.focus();
    }
    document.addEventListener("mousedown", onDocClick);
    document.addEventListener("keydown", onKey, claimEscape);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("keydown", onKey, claimEscape);
    };
  }, [open, setOpen, wrapRef, panelRef, triggerRef, keepOutsideFocus, claimEscape, within]);
}
