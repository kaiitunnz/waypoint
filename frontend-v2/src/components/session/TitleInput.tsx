"use client";

import { useLayoutEffect, useRef } from "react";

import type { TitleEditControls } from "@waypoint/web-core/hooks/useTitleEdit";

import styles from "./TitleInput.module.css";

// A title being renamed where it shows. It opens focused, with the whole title selected.
export function TitleInput(props: TitleEditControls["inputProps"]) {
  const ref = useRef<HTMLInputElement>(null);
  // A layout effect, so a `flushSync` from a touch handler focuses within the gesture; iOS raises
  // the keyboard for no other focus.
  useLayoutEffect(() => {
    const input = ref.current;
    if (!input) return;
    input.focus();
    // Backward, so a long title shows from its start.
    input.setSelectionRange(0, input.value.length, "backward");
  }, []);
  return (
    <input
      ref={ref}
      {...props}
      className={styles.input}
      size={1}
      aria-label="Session title"
      autoComplete="off"
      enterKeyHint="done"
    />
  );
}
