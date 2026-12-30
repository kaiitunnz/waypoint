"use client";

import { usePathname } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";

import { createHistoryLayer, type HistoryLayer } from "@waypoint/web-core/historyLayer";

interface LazyOverlayOptions {
  // The code did not load.
  onError: () => void;
  // The overlay is gone, however it went.
  onClosed?: () => void;
}

// One overlay over the page whose code is fetched on first use: ×, Back or a route change under it
// takes it down, and a second opening while one is under way or showing does nothing.
export function useLazyOverlay<T>({ onError, onClosed }: LazyOverlayOptions) {
  const [shown, setShown] = useState<{ value: T; route: string } | null>(null);
  const layer = useRef<HistoryLayer | null>(null);
  const busy = useRef(false);
  const pathname = usePathname();
  const route = useRef(pathname);
  const failed = useRef(onError);
  const closed = useRef(onClosed);
  useEffect(() => {
    failed.current = onError;
    closed.current = onClosed;
  });

  // Synchronous, so the focus goes back inside the tap that closed: iOS raises the keyboard only then.
  const dismiss = useCallback(() => {
    busy.current = false;
    flushSync(() => setShown(null));
    closed.current?.();
  }, []);
  const close = useCallback(() => {
    dismiss();
    layer.current?.close();
  }, [dismiss]);

  // A route change under it (a session picked elsewhere) takes it down.
  if (shown && shown.route !== pathname) setShown(null);
  useEffect(() => {
    route.current = pathname;
    busy.current = false;
    closed.current?.();
    // The current entry is the new route's, so this leaves history alone.
    layer.current?.close();
  }, [pathname]);

  const open = useCallback(
    <M,>(load: () => Promise<M>, show: (code: M) => T) => {
      if (busy.current) return;
      busy.current = true;
      const from = route.current;
      load().then(
        (code) => {
          if (route.current !== from) {
            busy.current = false;
            return;
          }
          layer.current ??= createHistoryLayer(window);
          layer.current.open(dismiss);
          setShown({ value: show(code), route: from });
        },
        () => {
          busy.current = false;
          failed.current();
        },
      );
    },
    [dismiss],
  );

  return { shown: shown?.value ?? null, open, close };
}
