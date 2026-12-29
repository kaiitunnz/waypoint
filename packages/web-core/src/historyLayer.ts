// One history entry that stands for an overlay, so Back closes it and stays on the page. The entry
// keeps the state under it, which a framework router reads.

const KEY = "waypointLayer";

export interface HistoryWindow {
  history: {
    readonly state: unknown;
    pushState(data: unknown, unused: string): void;
    back(): void;
  };
  addEventListener(type: "popstate", listener: () => void): void;
  removeEventListener(type: "popstate", listener: () => void): void;
}

export interface HistoryLayer {
  // Takes an entry; `onBack` runs when Back leaves it.
  open(onBack: () => void): void;
  // Gives the entry up, popping it while it is the current one.
  close(): void;
}

export function createHistoryLayer(win: HistoryWindow): HistoryLayer {
  let layer: { id: string; onBack: () => void } | null = null;
  // Our own `back()` has not landed yet.
  let popping = false;
  let listening = false;
  let serial = 0;

  const entryId = () => (win.history.state as Record<string, unknown> | null)?.[KEY];
  const push = () => {
    if (layer) win.history.pushState({ ...(win.history.state as object | null), [KEY]: layer.id }, "");
  };
  const listen = (on: boolean) => {
    if (on === listening) return;
    listening = on;
    if (on) win.addEventListener("popstate", onPop);
    else win.removeEventListener("popstate", onPop);
  };
  function onPop() {
    if (popping) {
      popping = false;
      push();
      listen(layer !== null);
      return;
    }
    if (!layer || entryId() === layer.id) return;
    const { onBack } = layer;
    layer = null;
    listen(false);
    onBack();
  }

  return {
    open(onBack) {
      layer = { id: `${Date.now()}-${++serial}`, onBack };
      listen(true);
      // An entry pushed before our own `back()` lands would be popped by it.
      if (!popping) push();
    },
    close() {
      if (!layer) return;
      const { id } = layer;
      layer = null;
      if (entryId() === id) {
        popping = true;
        win.history.back();
      } else if (!popping) {
        listen(false);
      }
    },
  };
}
