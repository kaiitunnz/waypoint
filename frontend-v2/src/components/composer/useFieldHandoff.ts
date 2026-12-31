"use client";

import { useLayoutEffect, type RefObject } from "react";

import type { ComposerHandoff } from "@waypoint/web-core/session/composerHandoff";

// Hands the message box's focus and caret to the box that replaces it when the screen behind it goes, and
// takes what the last one handed over.
export function useFieldHandoff(ref: RefObject<HTMLTextAreaElement | null>, handoff: ComposerHandoff | undefined, sessionId: string, disabled: boolean) {
  useLayoutEffect(() => {
    const node = ref.current;
    if (!handoff || !node) return;
    const leave = () => handoff.leave(sessionId, { start: node.selectionStart, end: node.selectionEnd });
    // A box whose session ends is disabled, and so blurred, before it goes: that blur hands it on too, until
    // the person presses or focuses something else.
    let blurred = false;
    const onBlur = () => {
      if (!node.disabled) return;
      blurred = true;
      leave();
    };
    const movedOn = () => {
      if (!blurred) return;
      blurred = false;
      handoff.forget();
    };
    node.addEventListener("blur", onBlur);
    document.addEventListener("pointerdown", movedOn, true);
    document.addEventListener("focusin", movedOn, true);
    // Runs while the box is still in the page, so it can be asked whether it has the focus.
    return () => {
      node.removeEventListener("blur", onBlur);
      document.removeEventListener("pointerdown", movedOn, true);
      document.removeEventListener("focusin", movedOn, true);
      if (document.activeElement === node) leave();
    };
  }, [ref, handoff, sessionId]);

  // Once it takes input: a box still loading its session cannot hold the focus.
  useLayoutEffect(() => {
    const node = ref.current;
    if (!handoff || !node || disabled) return;
    const caret = handoff.take(sessionId, node.value.length);
    const active = document.activeElement;
    // A switcher or another field opened while the conversation was being replaced keeps the focus.
    if (!caret || (active && active !== document.body && active !== node)) return;
    node.focus({ preventScroll: true });
    node.setSelectionRange(caret.start, caret.end);
    // A field at its full height does not scroll to a caret set from here.
    if (caret.end === node.value.length) node.scrollTop = node.scrollHeight;
  }, [ref, handoff, sessionId, disabled]);
}
