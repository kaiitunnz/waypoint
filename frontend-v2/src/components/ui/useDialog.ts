"use client";

import { useEffect, useRef, type RefObject } from "react";

import { openDialogLayer } from "@waypoint/web-core/hooks/dismissLayers";
import { isDialogSubmitKey, trapTabFocus } from "@waypoint/web-core/keyboard";

// Open dialogs, topmost last: only the topmost answers Escape, so a sheet opened
// from a modal closes alone.
const stack: { panel: RefObject<HTMLElement | null>; close: () => void }[] = [];
let scrollLocks = 0;

export function isTopDialog(panel: RefObject<HTMLElement | null>): boolean {
  return stack.at(-1)?.panel === panel;
}

export function closeTopDialog(): void {
  stack.at(-1)?.close();
}

// Behaviour every dialog shares: focus moves in and returns to the opener on
// close, Tab stays inside, Escape closes the topmost, and the page behind does
// not scroll. With `onSubmit`, Enter runs the dialog's primary action: from a
// single-line field, or with no field focused; Cmd/Ctrl+Enter from a multi-line
// one; never while another control has focus. See `focusAfter` for an opener
// that has gone.
export function useDialog(
  open: boolean,
  onClose: () => void,
  panel: RefObject<HTMLElement | null>,
  onSubmit?: () => void,
  returnFocus?: RefObject<HTMLElement | null>,
  // The element the focus goes back to, where it was taken before the dialog could.
  openedBy?: RefObject<HTMLElement | null>,
) {
  const back = useRef(returnFocus);
  const close = useRef(onClose);
  const submit = useRef(onSubmit);
  useEffect(() => {
    close.current = onClose;
    submit.current = onSubmit;
    back.current = returnFocus;
  });

  useEffect(() => {
    if (!open) {
      return;
    }
    const opener = openedBy?.current ?? (document.activeElement as HTMLElement | null);
    const entry = { panel, close: () => close.current() };
    stack.push(entry);
    const forget = openDialogLayer();
    if (scrollLocks++ === 0) {
      document.body.style.overflow = "hidden";
    }
    const node = panel.current;
    const target = node?.querySelector<HTMLElement>("[data-autofocus]") ?? node;
    target?.focus({ preventScroll: true });

    function onKeyDown(event: KeyboardEvent) {
      if (!isTopDialog(panel)) return;
      // A popover opened from the dialog is portaled outside it: it handles
      // Escape, and Tab cycles within it.
      const active = document.activeElement;
      const popover =
        active instanceof HTMLElement && !panel.current?.contains(active)
          ? active.closest<HTMLElement>('[role="dialog"]')
          : null;
      if (popover) {
        if (event.key === "Tab") trapTabFocus(event, popover, { preventWhenEmpty: true, tabStopsOnly: true });
        return;
      }
      if (event.key === "Escape") {
        // A field that used the key (clearing its query) has handled it.
        if (event.defaultPrevented) return;
        event.preventDefault();
        close.current();
        return;
      }
      if (submit.current && !event.defaultPrevented && isDialogSubmitKey(event, event.target)) {
        event.preventDefault();
        submit.current();
        return;
      }
      trapTabFocus(event, panel.current, { preventWhenEmpty: true, tabStopsOnly: true });
    }
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      forget();
      const under = stack[stack.indexOf(entry) - 1]?.panel.current ?? null;
      stack.splice(stack.indexOf(entry), 1);
      if (--scrollLocks === 0) {
        document.body.style.overflow = "";
      }
      focusAfter(opener, under, back.current?.current ?? null);
    };
  }, [open, panel, openedBy]);
}

function usable(node: HTMLElement | null): node is HTMLElement {
  return node !== null && node.isConnected && node !== document.body;
}

// The opener while it is there; else `fallback`, if it sits inside the dialog under the one that
// closed (or there is none); else that dialog.
function focusAfter(opener: HTMLElement | null, under: HTMLElement | null, fallback: HTMLElement | null) {
  let target: HTMLElement | null = null;
  if (usable(opener)) target = opener;
  else if (usable(fallback) && (!under || under.contains(fallback))) target = fallback;
  else if (under) target = under.querySelector<HTMLElement>("[data-autofocus]") ?? under;
  target?.focus?.({ preventScroll: true });
}
