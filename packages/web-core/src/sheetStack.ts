// The open sheets of a window, so a second one never lands on a first: the oldest is the host, and
// every later one shows as a page in the host's slot.

export interface SheetStackState<Slot> {
  host: number | null;
  // The sheet in front, which the host's handle and scrim close.
  top: number | null;
  // Where the host shows pages; null until it has one.
  slot: Slot | null;
}

export interface SheetHandle<Slot> {
  id: number;
  setSlot: (slot: Slot | null) => void;
  release: () => void;
}

export function createSheetStack<Slot>() {
  let sheets: { id: number; slot: Slot | null; close: () => void }[] = [];
  let state: SheetStackState<Slot> = { host: null, top: null, slot: null };
  let serial = 0;
  const listeners = new Set<() => void>();

  const publish = () => {
    const [host] = sheets;
    const next = { host: host?.id ?? null, top: sheets.at(-1)?.id ?? null, slot: host?.slot ?? null };
    if (next.host === state.host && next.top === state.top && next.slot === state.slot) return;
    state = next;
    listeners.forEach((notify) => notify());
  };

  return {
    // The same object until something changes, for `useSyncExternalStore`.
    state: () => state,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => void listeners.delete(listener);
    },
    register(close: () => void): SheetHandle<Slot> {
      const sheet = { id: ++serial, slot: null as Slot | null, close };
      sheets.push(sheet);
      publish();
      return {
        id: sheet.id,
        setSlot(slot) {
          sheet.slot = slot;
          publish();
        },
        release() {
          sheets = sheets.filter((other) => other !== sheet);
          publish();
        },
      };
    },
    closeTop() {
      sheets.at(-1)?.close();
    },
  };
}
