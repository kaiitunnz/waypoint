"use client";

import { useCallback, useEffect, useRef, useState } from "react";

// A yes or no put to the person through a dialog. `ask` holds the question until it is answered, so
// the dialog stays as asked while the state behind it moves on, and a newer question declines an
// open one. `moot` says nothing is left to ask, which declines it too.
export function useConfirmation<Question>(moot = false) {
  const [question, setQuestion] = useState<Question | null>(null);
  const pending = useRef<((yes: boolean) => void) | null>(null);
  const ask = useCallback((next: Question) => {
    pending.current?.(false);
    return new Promise<boolean>((resolve) => {
      pending.current = resolve;
      setQuestion(() => next);
    });
  }, []);
  const answer = useCallback((yes: boolean) => {
    const resolve = pending.current;
    pending.current = null;
    setQuestion(null);
    resolve?.(yes);
  }, []);
  useEffect(() => {
    if (moot) answer(false);
  }, [moot, answer]);
  return { question, ask, answer };
}
