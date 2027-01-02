"use client";

import { usePathname } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";

import { createHistoryLayer, type HistoryLayer } from "@waypoint/web-core/historyLayer";

import { useDefaultServer } from "@/lib/server-connections";

interface LazyOverlayOptions {
  // The code did not load.
  onError: () => void;
  // The overlay is gone, however it went.
  onClosed?: () => void;
}

// One overlay over the page whose code is fetched on first use: ×, Back, a route change or signing out
// of every server takes it down, and a second opening while one is under way or showing does nothing.
export function useLazyOverlay<T>({ onError, onClosed }: LazyOverlayOptions) {
  const [shown, setShown] = useState<{ value: T; route: string | null } | null>(null);
  const layer = useRef<HistoryLayer | null>(null);
  const busy = useRef(false);
  const pathname = usePathname();
  const route = useRef<string | null>(pathname);
  const signedIn = useDefaultServer() !== null;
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

  if (shown && (shown.route !== pathname || !signedIn)) setShown(null);
  useEffect(() => {
    // Null once signed out, so a load in flight opens nothing.
    route.current = signedIn ? pathname : null;
    busy.current = false;
    closed.current?.();
    // After a route change the current entry is the new route's, and this leaves history alone.
    layer.current?.close();
  }, [pathname, signedIn]);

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
