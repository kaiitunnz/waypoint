"use client";

import { useCallback, useRef, useState } from "react";

// A yes or no put to the person through a dialog: `ask` resolves once `answer` is called. A newer
// question declines an open one.
export function useConfirmation() {
  const [open, setOpen] = useState(false);
  const pending = useRef<((yes: boolean) => void) | null>(null);
  const ask = useCallback(() => {
    pending.current?.(false);
    return new Promise<boolean>((resolve) => {
      pending.current = resolve;
      setOpen(true);
    });
  }, []);
  const answer = useCallback((yes: boolean) => {
    const resolve = pending.current;
    pending.current = null;
    setOpen(false);
    resolve?.(yes);
  }, []);
  return { open, ask, answer };
}
