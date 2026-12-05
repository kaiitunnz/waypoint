"use client";

import { useLayoutEffect, useRef } from "react";

import type { TitleEditControls } from "@waypoint/web-core/hooks/useTitleEdit";

import { TextInput } from "@/components/ui/Field";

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
    input.setSelectionRange(0, input.value.length, "backward");
    // A long title shows from its start, as it did before the field.
    input.scrollLeft = 0;
  }, []);
  return (
    <TextInput
      ref={ref}
      {...props}
      className={styles.title}
      size={1}
      aria-label="Session title"
      autoComplete="off"
      enterKeyHint="done"
    />
  );
}
