import { createFrameRestore, frameIsShort } from "./frameRestore";
import {
  KEYBOARD_CLOSED,
  panDesync,
  viewportShrunk,
  watchKeyboard,
  type FocusTarget,
  type KeyboardDocument,
  type KeyboardState,
  type KeyboardWindow,
} from "./keyboardInset";
import type { Band } from "./revealField";

export interface Box {
  height(): number;
  // Where its top edge lies in `getBoundingClientRect` coordinates.
  top(): number;
  remove(): void;
}

export interface BoxHost {
  // A hidden box to measure against: the fixed `inset: 0` frame the full-screen layouts fill, or the
  // physical screen (`100lvh`).
  measure(kind: "frame" | "screen"): Box;
  // Makes the document taller than any screen; the returned function undoes it.
  lift(): () => void;
}

export interface TouchViewportWindow extends KeyboardWindow {
  scrollY: number;
  setTimeout(callback: () => void, ms: number): number;
  clearTimeout(handle: number): void;
}

// The viewport and the selection have to be quiet this long, and no finger down, before the scroll position
// is compared with the pan: iOS settles its own pan within a frame or two of the keyboard rising.
const SETTLE_MS = 120;

export interface TouchViewportEnv {
  win: TouchViewportWindow;
  doc: KeyboardDocument;
  host: BoxHost;
  // An iOS home-screen app, the one client that leaves the frame short of the screen.
  homeScreenApp: boolean;
  publish(state: KeyboardState): void;
  // `visible` is the part of the screen the keyboard leaves free, in `getBoundingClientRect` coordinates.
  reveal(visible: Band): void;
  // Moves the scroll position off its place and back, which makes iOS read the pan again.
  nudgeScroll(): void;
}

// Publishes the on-screen keyboard, reveals the focused field when the keyboard rises, its visible
// height changes or focus moves to another field, and in a home-screen app restores the frame the
// keyboard leaves short and, once per keyboard rise, nudges the scroll when the rise settles with the
// scroll position below the viewport's offset. Each reading `watchKeyboard` takes drives all three;
// the restore gate measures the boxes live. Returns a stop.
export function watchTouchViewport({ win, doc, host, homeScreenApp, publish, reveal, nudgeScroll }: TouchViewportEnv): () => void {
  const viewport = win.visualViewport;
  if (!viewport) {
    publish(KEYBOARD_CLOSED);
    return () => {};
  }
  const frame = host.measure("frame");
  const screen = homeScreenApp ? host.measure("screen") : null;
  const restore = screen
    ? createFrameRestore({
        // Not while the keyboard is in the way, whether or not a field has focus: a keyboard dismissed
        // with its field still focused is the case to restore.
        isShort: () => !viewportShrunk(frame.height(), viewport.height) && frameIsShort(screen.height(), frame.height()),
        lift: () => host.lift(),
        setTimeout: (callback, ms) => win.setTimeout(callback, ms),
        clearTimeout: (handle) => win.clearTimeout(handle),
      })
    : null;

  let state = KEYBOARD_CLOSED;
  let focus: FocusTarget | null = null;
  let revealFrame: number | null = null;
  let settleTimer: number | null = null;
  let touching = false;
  // A nudge that leaves the state as it was is not repeated: it would only make the page jitter.
  let nudged = false;
  const stopSettle = () => {
    if (settleTimer !== null) win.clearTimeout(settleTimer);
    settleTimer = null;
  };
  const settle = () => {
    settleTimer = null;
    if (nudged || touching || panDesync(win.scrollY, viewport.offsetTop) === 0) return;
    nudged = true;
    nudgeScroll();
  };
  const waitForQuiet = () => {
    stopSettle();
    if (homeScreenApp && state.visibleHeight !== null) settleTimer = win.setTimeout(settle, SETTLE_MS);
  };
  const visibleBand = (): Band => {
    // The frame's top edge says how far the page is panned in these coordinates: iOS reports them relative to
    // the screen, an engine that follows the spec relative to the layout viewport.
    const top = viewport.offsetTop + frame.top();
    return { top, bottom: top + viewport.height };
  };
  const stop = watchKeyboard(win, doc, () => frame.height(), (reading) => {
    const next = reading.state;
    const resized = next.visibleHeight !== state.visibleHeight;
    if (resized || next.inset !== state.inset) publish(next);
    restore?.check();
    if (next.visibleHeight !== null) {
      if (resized) {
        // The published values reach the layout a frame later.
        if (revealFrame !== null) win.cancelAnimationFrame(revealFrame);
        revealFrame = win.requestAnimationFrame(() => {
          revealFrame = null;
          reveal(visibleBand());
        });
      } else if (reading.focus !== focus) {
        reveal(visibleBand());
      }
    } else {
      nudged = false;
    }
    state = next;
    focus = reading.focus;
    waitForQuiet();
  });

  // A finger on the screen is the person scrolling or dragging a selection handle; the scroll is theirs.
  const touchStart = () => void (touching = true);
  const touchEnd = () => {
    touching = false;
    waitForQuiet();
  };
  win.addEventListener("touchstart", touchStart, { passive: true });
  win.addEventListener("touchend", touchEnd, { passive: true });
  win.addEventListener("touchcancel", touchEnd, { passive: true });
  doc.addEventListener("selectionchange", waitForQuiet);

  return () => {
    stop();
    win.removeEventListener("touchstart", touchStart);
    win.removeEventListener("touchend", touchEnd);
    win.removeEventListener("touchcancel", touchEnd);
    doc.removeEventListener("selectionchange", waitForQuiet);
    restore?.dispose();
    stopSettle();
    if (revealFrame !== null) win.cancelAnimationFrame(revealFrame);
    frame.remove();
    screen?.remove();
    publish(KEYBOARD_CLOSED);
  };
}
