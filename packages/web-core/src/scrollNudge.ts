import type { Listenable, ListenerEvent } from "./keyboardInset";

// An iOS home-screen app can settle a keyboard rise with the scroll position below the visual viewport's
// offset, which leaves the layout ending above the keyboard and the caret drawn below its field. The nudge
// moves the scroll by one pixel and back once per rise to prompt iOS to read the pan again.

// Under this the gap between the scroll position and the offset is rounding.
const TOLERANCE = 8;

// iOS settles its own pan within a frame or two of the keyboard rising; the viewport and the selection stay
// quiet this long before the scroll position is compared with the offset.
const SETTLE_MS = 120;

// A settled pan reads the same in the scroll position and the offset.
export function scrollIsBelowOffset(scrollY: number, visualOffsetTop: number): boolean {
  return Math.round(scrollY - visualOffsetTop) >= TOLERANCE;
}

export interface ScrollNudgeWindow extends Listenable {
  scrollY: number;
  scrollTo(x: number, y: number): void;
  requestAnimationFrame(callback: () => void): number;
  cancelAnimationFrame(handle: number): void;
  setTimeout(callback: () => void, ms: number): number;
  clearTimeout(handle: number): void;
}

export interface ScrollNudgeEnv {
  win: ScrollNudgeWindow;
  doc: Listenable;
  offsetTop(): number;
}

export interface ScrollNudge {
  // Call after every keyboard reading.
  check(keyboardUp: boolean): void;
  dispose(): void;
}

export function createScrollNudge({ win, doc, offsetTop }: ScrollNudgeEnv): ScrollNudge {
  let keyboardUp = false;
  let touching = false;
  // One nudge per keyboard rise: repeating one that did not help would only make the page jitter.
  let nudged = false;
  let timer: number | null = null;
  let pending: { frame: number; from: number } | null = null;

  const stopWait = () => {
    if (timer !== null) win.clearTimeout(timer);
    timer = null;
  };
  const nudge = () => {
    const from = win.scrollY;
    win.scrollTo(0, from - 1);
    pending = {
      from,
      frame: win.requestAnimationFrame(() => {
        pending = null;
        win.scrollTo(0, from);
      }),
    };
  };
  const settle = () => {
    timer = null;
    if (nudged || !scrollIsBelowOffset(win.scrollY, offsetTop())) return;
    nudged = true;
    nudge();
  };
  const wait = () => {
    stopWait();
    if (keyboardUp && !touching) timer = win.setTimeout(settle, SETTLE_MS);
  };
  // A finger on the screen is the person scrolling or dragging a selection handle; the scroll is theirs.
  const touch = (event: ListenerEvent) => {
    touching = (event.touches?.length ?? 0) > 0;
    wait();
  };

  const touchTypes = ["touchstart", "touchend", "touchcancel"];
  for (const type of touchTypes) win.addEventListener(type, touch, { passive: true });
  doc.addEventListener("selectionchange", wait);

  return {
    check(up) {
      keyboardUp = up;
      if (!up) nudged = false;
      wait();
    },
    dispose() {
      for (const type of touchTypes) win.removeEventListener(type, touch);
      doc.removeEventListener("selectionchange", wait);
      stopWait();
      if (pending) {
        win.cancelAnimationFrame(pending.frame);
        win.scrollTo(0, pending.from);
        pending = null;
      }
    },
  };
}
