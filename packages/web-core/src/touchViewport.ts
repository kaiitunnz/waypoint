import { createFrameRestore, frameIsShort } from "./frameRestore";
import {
  KEYBOARD_CLOSED,
  panDesync,
  panOverrun,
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

// The viewport has to be quiet this long before it counts as settled: iOS settles its own pan within a
// frame or two.
const SETTLE_MS = 120;

// A pan that survives this many corrections is left alone.
const MAX_CORRECTIONS = 2;

export interface TouchViewportEnv {
  win: TouchViewportWindow;
  doc: KeyboardDocument;
  host: BoxHost;
  // An iOS home-screen app, the one client that leaves the frame short of the screen.
  homeScreenApp: boolean;
  publish(state: KeyboardState): void;
  // `visible` is the part of the screen the keyboard leaves free, in `getBoundingClientRect` coordinates.
  reveal(visible: Band): void;
  // Scrolls the document up by `px`, back to where the frame meets the keyboard.
  correctPan(px: number): void;
  // Moves the scroll position off its place and back, which makes iOS read the pan again.
  nudgeScroll(): void;
  // Asks for the caret again, which WebKit draws from the scroll position it last saw.
  resyncCaret(): void;
}

// Publishes the on-screen keyboard, reveals the focused field when the keyboard rises, its visible
// height changes or focus moves to another field, corrects a pan the frame cannot follow and asks for
// the caret again once the viewport has settled, and in a home-screen app restores the frame the
// keyboard leaves short. Each reading `watchKeyboard` takes drives all of them; the restore gate and
// the pan check measure the boxes live. Returns a stop.
export function watchTouchViewport({ win, doc, host, homeScreenApp, publish, reveal, correctPan, nudgeScroll, resyncCaret }: TouchViewportEnv): () => void {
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
  let needsCaret = false;
  let corrections = 0;
  const overrun = () => panOverrun(frame.height(), viewport.height, viewport.offsetTop);
  // Only a home-screen app reports the pan in the offset; elsewhere the offset is relative to the layout viewport.
  const desync = () => (homeScreenApp ? panDesync(win.scrollY, viewport.offsetTop) : 0);
  const stopSettle = () => {
    if (settleTimer !== null) win.clearTimeout(settleTimer);
    settleTimer = null;
  };
  const settle = () => {
    settleTimer = null;
    const px = overrun();
    if (px > 0 && corrections < MAX_CORRECTIONS) {
      corrections += 1;
      correctPan(px);
      // The scroll's own readings start the next wait; this one covers a scroll that changes nothing.
      settleTimer = win.setTimeout(settle, SETTLE_MS);
      return;
    }
    if (desync() > 0 && corrections < MAX_CORRECTIONS) {
      corrections += 1;
      nudgeScroll();
      settleTimer = win.setTimeout(settle, SETTLE_MS);
      return;
    }
    if (needsCaret) {
      needsCaret = false;
      resyncCaret();
    }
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
    stopSettle();
    if (next.visibleHeight === null) {
      needsCaret = false;
      corrections = 0;
    } else {
      if (overrun() === 0 && desync() === 0) corrections = 0;
      if (resized || reading.focus !== focus) needsCaret = true;
      settleTimer = win.setTimeout(settle, SETTLE_MS);
    }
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
    }
    state = next;
    focus = reading.focus;
  });

  return () => {
    stop();
    restore?.dispose();
    stopSettle();
    if (revealFrame !== null) win.cancelAnimationFrame(revealFrame);
    frame.remove();
    screen?.remove();
    publish(KEYBOARD_CLOSED);
  };
}
