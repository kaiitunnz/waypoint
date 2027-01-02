"use client";

import { useCallback, useEffect, useRef, useState } from "react";

// A form's request in flight. `start` answers the signal to send it with, which `abandon` or the
// form going aborts; `finish` ends the wait of one that was not abandoned.
export function useAttempt() {
  const [busy, setBusy] = useState(false);
  const attempt = useRef<AbortController | null>(null);
  useEffect(() => () => attempt.current?.abort(), []);

  const start = useCallback(() => {
    const next = new AbortController();
    attempt.current = next;
    setBusy(true);
    return next.signal;
  }, []);
  const abandon = useCallback(() => {
    attempt.current?.abort();
    setBusy(false);
  }, []);
  const finish = useCallback((signal: AbortSignal) => {
    if (!signal.aborted) setBusy(false);
  }, []);

  return { busy, start, abandon, finish };
}
