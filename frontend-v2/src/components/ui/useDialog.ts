"use client";

import { useEffect, useId, useRef, type RefObject } from "react";

import { isDialogSubmitKey, trapTabFocus } from "@waypoint/web-core/keyboard";

// Open dialogs, topmost last: only the topmost answers Escape, so a sheet opened
// from a modal closes alone.
const stack: string[] = [];
let scrollLocks = 0;

// Behaviour every dialog shares: focus moves in and returns to the opener on
// close, Tab stays inside, Escape closes the topmost, and the page behind does
// not scroll. With `onSubmit`, Enter runs the dialog's primary action: from a
// single-line field, or with no field focused; Cmd/Ctrl+Enter from a multi-line
// one; never while another control has focus.
export function useDialog(
  open: boolean,
  onClose: () => void,
  panel: RefObject<HTMLElement | null>,
  onSubmit?: () => void,
) {
  const id = useId();
  const close = useRef(onClose);
  const submit = useRef(onSubmit);
  useEffect(() => {
    close.current = onClose;
    submit.current = onSubmit;
  });

  useEffect(() => {
    if (!open) {
      return;
    }
    const opener = document.activeElement as HTMLElement | null;
    stack.push(id);
    if (scrollLocks++ === 0) {
      document.body.style.overflow = "hidden";
    }
    const node = panel.current;
    const target = node?.querySelector<HTMLElement>("[data-autofocus]") ?? node;
    target?.focus({ preventScroll: true });

    function onKeyDown(event: KeyboardEvent) {
      if (stack[stack.length - 1] !== id) return;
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
      stack.splice(stack.indexOf(id), 1);
      if (--scrollLocks === 0) {
        document.body.style.overflow = "";
      }
      opener?.focus?.({ preventScroll: true });
    };
  }, [open, id, panel]);
}
