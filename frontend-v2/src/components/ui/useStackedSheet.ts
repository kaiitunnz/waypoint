"use client";

import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";

import { createSheetStack, type SheetHandle } from "@waypoint/web-core/sheetStack";

export const sheetStack = createSheetStack<HTMLElement>();

// Set inside a sheet or a drawer, where a short list opens as a menu.
export const InSheetContext = createContext(false);
export const useInSheet = () => useContext(InSheetContext);

const onServer = { host: null, top: null, slot: null };

// A sheet's or a drawer's place among those open. The first is the host, drawn where it is; a later
// one is a page of the host, and `waiting` until the host can show it.
export function useStackedSheet(open: boolean, onClose: () => void) {
  const state = useSyncExternalStore(sheetStack.subscribe, sheetStack.state, () => onServer);
  const [own, setOwn] = useState<number | null>(null);
  const handle = useRef<SheetHandle<HTMLElement> | null>(null);
  const slot = useRef<HTMLElement | null>(null);
  const close = useRef(onClose);
  useEffect(() => {
    close.current = onClose;
  });

  // Before paint, so one that closes in the same commit has left before another takes its place.
  useLayoutEffect(() => {
    if (!open) return;
    const sheet = sheetStack.register(() => close.current());
    handle.current = sheet;
    sheet.setSlot(slot.current);
    setOwn(sheet.id);
    return () => {
      sheet.release();
      handle.current = null;
      setOwn(null);
    };
  }, [open]);

  const setSlot = useCallback((element: HTMLElement | null) => {
    slot.current = element;
    handle.current?.setSlot(element);
  }, []);

  const isHost = own === null ? state.host === null : state.host === own;
  const place: "host" | "page" | "waiting" = isHost ? "host" : own !== null && state.slot ? "page" : "waiting";
  return {
    place,
    // Closes the page in front, where the host shows one.
    dismiss: isHost && own !== null && state.top !== own ? sheetStack.closeTop : onClose,
    slot: state.slot,
    setSlot,
  };
}
