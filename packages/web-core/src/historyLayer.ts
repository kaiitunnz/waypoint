// A history entry that stands for an overlay, so Back closes it and stays on the page. The entry
// keeps the state under it, which a framework router reads. The layers of a window form one stack:
// Back takes the topmost.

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

interface Entry {
  // Set as the entry is pushed, and higher for every later push, reloads included.
  serial: number | null;
  onBack: () => void;
}

interface Stack {
  add(onBack: () => void): Entry;
  remove(entry: Entry): void;
}

const stacks = new WeakMap<HistoryWindow, Stack>();

function createStack(win: HistoryWindow): Stack {
  // Open layers, oldest first.
  let entries: Entry[] = [];
  // Our own `back()` has not landed yet.
  let popping = false;
  let listening = false;
  let last = Date.now();

  const current = () => {
    const serial = (win.history.state as Record<string, unknown> | null)?.[KEY];
    return typeof serial === "number" ? serial : null;
  };
  const push = (entry: Entry) => {
    entry.serial = ++last;
    win.history.pushState({ ...(win.history.state as object | null), [KEY]: entry.serial }, "");
  };
  const back = () => {
    popping = true;
    win.history.back();
  };
  // An entry whose layer closed out of turn is passed over.
  const skipDead = () => {
    const at = current();
    if (at === null || entries.some((entry) => entry.serial === at)) return false;
    back();
    return true;
  };
  const settle = () => {
    if (entries.length > 0 || popping || !listening) return;
    listening = false;
    win.removeEventListener("popstate", onPop);
  };

  function onPop() {
    if (popping) {
      popping = false;
      // An entry pushed before our own `back()` landed would have been popped by it.
      if (!skipDead()) entries.filter((entry) => entry.serial === null).forEach(push);
      settle();
      return;
    }
    const at = current() ?? 0;
    const left = entries.filter((entry) => entry.serial !== null && entry.serial > at).reverse();
    if (left.length === 0) return;
    entries = entries.filter((entry) => !left.includes(entry));
    left.forEach((entry) => entry.onBack());
    if (entries.length > 0) skipDead();
    settle();
  }

  return {
    add(onBack) {
      const entry: Entry = { serial: null, onBack };
      entries.push(entry);
      if (!listening) {
        listening = true;
        win.addEventListener("popstate", onPop);
      }
      if (!popping) push(entry);
      return entry;
    },
    remove(entry) {
      if (!entries.includes(entry)) return;
      entries = entries.filter((other) => other !== entry);
      if (!popping && entry.serial !== null && current() === entry.serial) back();
      settle();
    },
  };
}

export function createHistoryLayer(win: HistoryWindow): HistoryLayer {
  let stack = stacks.get(win);
  if (!stack) {
    stack = createStack(win);
    stacks.set(win, stack);
  }
  const shared = stack;
  let entry: Entry | null = null;

  return {
    open(onBack) {
      if (entry) shared.remove(entry);
      entry = shared.add(onBack);
    },
    close() {
      if (!entry) return;
      shared.remove(entry);
      entry = null;
    },
  };
}
