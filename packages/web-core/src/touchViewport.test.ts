import { describe, expect, it, vi } from "vitest";

import { KEYBOARD_CLOSED, type FocusTarget, type KeyboardDocument } from "./keyboardInset";
import { watchTouchViewport, type BoxHost, type TouchViewportWindow } from "./touchViewport";

const INPUT: FocusTarget = { tagName: "INPUT", type: "text" };
const TEXTAREA: FocusTarget = { tagName: "TEXTAREA" };

function target() {
  const events = new EventTarget();
  const added: string[] = [];
  return {
    added,
    addEventListener: (type: string, listener: (event: Event) => void) => {
      added.push(type);
      events.addEventListener(type, listener);
    },
    removeEventListener: (type: string, listener: (event: Event) => void) => events.removeEventListener(type, listener),
    fire: (type: string, props: object = {}) => events.dispatchEvent(Object.assign(new Event(type), props)),
  };
}

// An iPhone 852px tall: `screen` is what `100lvh` measures, `frame` the fixed `inset: 0` box.
function setup({ homeScreenApp = false, visualViewport = true, frame = 852, visible = 852 } = {}) {
  const heights = { frame, screen: 852 };
  const tops = { frame: 0, screen: 0 };
  const boxes: { kind: "frame" | "screen" | "lift"; removed: boolean }[] = [];
  const host: BoxHost = {
    measure(kind) {
      const box = { kind, removed: false };
      boxes.push(box);
      return { height: () => heights[kind], top: () => tops[kind], remove: () => void (box.removed = true) };
    },
    lift() {
      const box = { kind: "lift" as const, removed: false };
      boxes.push(box);
      return () => void (box.removed = true);
    },
  };
  const viewportEvents = target();
  const viewport = Object.assign(viewportEvents, { height: visible, offsetTop: 0, scale: 1 });
  const winEvents = target();
  const docEvents = target();
  const doc = Object.assign(docEvents, { activeElement: null as FocusTarget | null });

  let now = 0;
  let next = 1;
  const timers = new Map<number, { at: number; callback: () => void }>();
  const frames = new Map<number, () => void>();
  const scrolls: number[] = [];
  const win = Object.assign(winEvents, {
    scrollY: 0,
    scrollTo: (_x: number, y: number) => {
      scrolls.push(y);
      win.scrollY = y;
    },
    visualViewport: visualViewport ? viewport : null,
    requestAnimationFrame: (callback: () => void) => {
      const handle = next++;
      frames.set(handle, callback);
      return handle;
    },
    cancelAnimationFrame: (handle: number) => void frames.delete(handle),
    setTimeout: (callback: () => void, ms: number) => {
      const handle = next++;
      timers.set(handle, { at: now + ms, callback });
      return handle;
    },
    clearTimeout: (handle: number) => void timers.delete(handle),
  });

  const published: unknown[] = [];
  const reveal = vi.fn();
  const stop = watchTouchViewport({
    win: win as unknown as TouchViewportWindow,
    doc: doc as unknown as KeyboardDocument,
    host,
    homeScreenApp,
    publish: (state) => void published.push(state),
    reveal,
  });

  // Runs the animation frames queued so far.
  const flush = () => [...frames].forEach(([handle, callback]) => (frames.delete(handle), callback()));
  const advance = (ms: number) => {
    const end = now + ms;
    for (;;) {
      const due = [...timers.entries()].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
      if (!due) break;
      timers.delete(due[0]);
      now = due[1].at;
      due[1].callback();
    }
    now = end;
  };
  // The nudges in the tests start from a scroll position of 310 and go to 309.
  const nudges = () => scrolls.filter((y) => y === 309).length;
  const lifts = () => boxes.filter((box) => box.kind === "lift");
  const keyboardUp = (visible = 483, offsetTop = 310) => {
    viewport.height = visible;
    viewport.offsetTop = offsetTop;
    viewport.fire("resize");
    flush();
  };
  return { heights, tops, boxes, viewport, win, doc, published, reveal, scrolls, nudges, stop, flush, advance, lifts, keyboardUp, timers, frames };
}

describe("watchTouchViewport", () => {
  describe("the keyboard", () => {
    it("is measured against the frame box, not the screen", () => {
      const { heights, viewport, doc, published, flush } = setup();
      doc.activeElement = INPUT;
      heights.frame = 793;
      viewport.height = 483;
      viewport.offsetTop = 310;
      viewport.fire("resize");
      flush();
      expect(published).toEqual([{ inset: 0, visibleHeight: 483 }]);
    });

    it("publishes each change once, and nothing for a read that changes nothing", () => {
      const { doc, viewport, published, flush, keyboardUp } = setup();
      doc.activeElement = INPUT;
      keyboardUp(516, 0);
      viewport.fire("scroll");
      flush();
      expect(published).toEqual([{ inset: 336, visibleHeight: 516 }]);
      keyboardUp(852, 0);
      expect(published).toEqual([{ inset: 336, visibleHeight: 516 }, KEYBOARD_CLOSED]);
    });

    it("follows a pan of the visual viewport in the inset", () => {
      const { doc, published, keyboardUp } = setup();
      doc.activeElement = INPUT;
      keyboardUp(516, 0);
      keyboardUp(516, 100);
      expect(published.at(-1)).toEqual({ inset: 236, visibleHeight: 516 });
    });
  });

  describe("revealing the focused field", () => {
    it("waits a frame after the keyboard rises, for the layout to take the published values", () => {
      const { doc, reveal, keyboardUp, flush } = setup();
      doc.activeElement = INPUT;
      keyboardUp(516, 0);
      expect(reveal).not.toHaveBeenCalled();
      flush();
      expect(reveal).toHaveBeenCalledTimes(1);
    });

    it("does not reveal again when the visual viewport only pans", () => {
      const { doc, reveal, keyboardUp, flush } = setup();
      doc.activeElement = INPUT;
      keyboardUp(516, 0);
      flush();
      keyboardUp(516, 60);
      keyboardUp(516, 120);
      flush();
      expect(reveal).toHaveBeenCalledTimes(1);
    });

    it("reveals again when the visible height changes", () => {
      const { doc, reveal, keyboardUp, flush } = setup();
      doc.activeElement = INPUT;
      keyboardUp(516, 0);
      flush();
      keyboardUp(480, 0);
      flush();
      expect(reveal).toHaveBeenCalledTimes(2);
    });

    it("reveals at once when focus moves to another field while the keyboard is up", () => {
      const { doc, reveal, keyboardUp, flush } = setup();
      doc.activeElement = INPUT;
      keyboardUp(516, 0);
      flush();
      reveal.mockClear();
      doc.activeElement = TEXTAREA;
      doc.fire("focusin");
      flush();
      expect(reveal).toHaveBeenCalledTimes(1);
    });

    it("does not reveal while no keyboard is up", () => {
      const { doc, reveal, flush } = setup();
      doc.activeElement = INPUT;
      doc.fire("focusin");
      flush();
      doc.activeElement = TEXTAREA;
      doc.fire("focusin");
      flush();
      expect(reveal).not.toHaveBeenCalled();
    });
  });

  describe("restoring the frame", () => {
    it("is inert outside a home-screen app: no screen box, no lift", () => {
      const { boxes, heights, win, flush, advance, lifts } = setup({ homeScreenApp: false });
      heights.frame = 793;
      win.fire("resize");
      flush();
      advance(5000);
      expect(boxes.map((box) => box.kind)).toEqual(["frame"]);
      expect(lifts()).toHaveLength(0);
    });

    it("lifts at once, and lets go when the frame is back", () => {
      const { boxes, heights, win, flush, advance, lifts } = setup({ homeScreenApp: true });
      expect(boxes.some((box) => box.kind === "screen")).toBe(true);
      heights.frame = 793;
      win.fire("resize");
      flush();
      advance(0);
      expect(lifts()).toHaveLength(1);
      heights.frame = 852;
      advance(60);
      expect(lifts()[0].removed).toBe(true);
    });

    it("lifts a frame found short at launch, with no event", () => {
      const { advance, lifts } = setup({ homeScreenApp: true, frame: 793, visible: 793 });
      advance(0);
      expect(lifts()).toHaveLength(1);
    });

    it("never lifts while the keyboard is up", () => {
      const { doc, heights, advance, lifts, keyboardUp } = setup({ homeScreenApp: true });
      doc.activeElement = INPUT;
      heights.frame = 793;
      keyboardUp(483, 310);
      advance(5000);
      expect(lifts()).toHaveLength(0);
    });

    it("never lifts while the keyboard is up under a pinch zoom, which reads as no keyboard", () => {
      const { doc, heights, viewport, published, advance, lifts, keyboardUp } = setup({ homeScreenApp: true });
      doc.activeElement = INPUT;
      heights.frame = 793;
      viewport.scale = 2;
      keyboardUp(400, 0);
      advance(5000);
      expect(published).toEqual([]);
      expect(lifts()).toHaveLength(0);
    });

    it("lifts once the keyboard is dismissed with the field still focused", () => {
      const { doc, heights, advance, lifts, keyboardUp } = setup({ homeScreenApp: true });
      doc.activeElement = INPUT;
      heights.frame = 793;
      keyboardUp(483, 310);
      advance(5000);
      keyboardUp(793, 0);
      advance(0);
      expect(lifts()).toHaveLength(1);
    });

    it("drops a lift that is pending when the keyboard rises before it runs", () => {
      const { doc, heights, win, timers, flush, advance, lifts, keyboardUp } = setup({ homeScreenApp: true });
      doc.activeElement = INPUT;
      heights.frame = 793;
      win.fire("resize");
      flush();
      expect(timers.size).toBe(1);
      keyboardUp(483, 310);
      advance(0);
      expect(lifts()).toHaveLength(0);
    });

    it("restores a frame that turns short with no keyboard change", () => {
      const { heights, win, flush, advance, lifts } = setup({ homeScreenApp: true });
      advance(5000);
      expect(lifts()).toHaveLength(0);
      heights.frame = 793;
      win.fire("resize");
      flush();
      advance(0);
      expect(lifts()).toHaveLength(1);
    });
  });

  describe("stopping", () => {
    it("removes its boxes, cancels what is pending, publishes the keyboard closed and stops listening", () => {
      const { boxes, doc, heights, published, stop, timers, frames, win, keyboardUp, flush } = setup({ homeScreenApp: true });
      doc.activeElement = INPUT;
      heights.frame = 793;
      keyboardUp(483, 310);
      keyboardUp(793, 0);
      win.fire("resize");
      stop();
      expect(boxes.every((box) => box.removed)).toBe(true);
      expect(timers.size).toBe(0);
      expect(frames.size).toBe(0);
      expect(published.at(-1)).toEqual(KEYBOARD_CLOSED);
      const count = published.length;
      keyboardUp(483, 310);
      flush();
      expect(published).toHaveLength(count);
    });

    it("cancels a reveal still pending", () => {
      const { doc, reveal, frames, stop, keyboardUp, flush } = setup();
      doc.activeElement = INPUT;
      keyboardUp(516, 0);
      expect(frames.size).toBe(1);
      stop();
      flush();
      expect(frames.size).toBe(0);
      expect(reveal).not.toHaveBeenCalled();
    });

    it("publishes closed once and makes no boxes in a browser without a visual viewport", () => {
      const { boxes, published } = setup({ visualViewport: false, homeScreenApp: true });
      expect(published).toEqual([KEYBOARD_CLOSED]);
      expect(boxes).toHaveLength(0);
    });
  });

  describe("a scroll position that disagrees with the pan", () => {
    // After a rise iOS can settle with the viewport's offset 59 above the scroll position (offset 251, scroll
    // 310), the layout and the caret 59 short of the keyboard; a good rise reads the same in both.
    const desynced = (ctx: ReturnType<typeof setup>) => {
      ctx.doc.activeElement = TEXTAREA;
      ctx.heights.frame = 793;
      ctx.win.scrollY = 310;
      ctx.keyboardUp(483, 251);
    };

    it("is nudged once the viewport has been quiet, in a home-screen app", () => {
      const ctx = setup({ homeScreenApp: true });
      desynced(ctx);
      ctx.advance(119);
      expect(ctx.nudges()).toBe(0);
      ctx.advance(1);
      expect(ctx.nudges()).toBe(1);
    });

    it("listens for touches and selection changes only in a home-screen app", () => {
      const phone = setup();
      expect(phone.win.added).not.toContain("touchstart");
      expect(phone.doc.added).not.toContain("selectionchange");
      const app = setup({ homeScreenApp: true });
      expect(app.win.added).toEqual(expect.arrayContaining(["touchstart", "touchend", "touchcancel"]));
      expect(app.doc.added).toContain("selectionchange");
    });

    it("is not nudged outside a home-screen app, where the offset is relative to the layout viewport", () => {
      const ctx = setup();
      desynced(ctx);
      ctx.advance(1000);
      expect(ctx.nudges()).toBe(0);
    });

    it("is not nudged when the scroll and the offset agree", () => {
      const ctx = setup({ homeScreenApp: true });
      ctx.doc.activeElement = TEXTAREA;
      ctx.heights.frame = 793;
      ctx.win.scrollY = 310;
      ctx.keyboardUp(483, 310);
      ctx.advance(1000);
      expect(ctx.nudges()).toBe(0);
    });

    it("is not nudged with the keyboard closed", () => {
      const ctx = setup({ homeScreenApp: true });
      ctx.win.scrollY = 310;
      ctx.keyboardUp(852, 0);
      ctx.advance(1000);
      expect(ctx.nudges()).toBe(0);
    });

    it("is measured when the wait ends, not when it began", () => {
      const ctx = setup({ homeScreenApp: true });
      desynced(ctx);
      ctx.viewport.offsetTop = 310;
      ctx.advance(1000);
      expect(ctx.nudges()).toBe(0);
    });

    it("waits again after every reading of the viewport", () => {
      const ctx = setup({ homeScreenApp: true });
      desynced(ctx);
      ctx.advance(100);
      ctx.viewport.fire("scroll");
      ctx.flush();
      ctx.advance(100);
      expect(ctx.nudges()).toBe(0);
      ctx.advance(20);
      expect(ctx.nudges()).toBe(1);
    });

    it("waits again after the selection changes", () => {
      const ctx = setup({ homeScreenApp: true });
      desynced(ctx);
      ctx.advance(100);
      ctx.doc.fire("selectionchange");
      ctx.advance(100);
      expect(ctx.nudges()).toBe(0);
      ctx.advance(20);
      expect(ctx.nudges()).toBe(1);
    });

    it("is left alone while a finger is down, and nudged once it is lifted and the wait is over", () => {
      const ctx = setup({ homeScreenApp: true });
      desynced(ctx);
      ctx.win.fire("touchstart", { touches: { length: 1 } });
      ctx.advance(1000);
      expect(ctx.nudges()).toBe(0);
      ctx.win.fire("touchend", { touches: { length: 0 } });
      ctx.advance(119);
      expect(ctx.nudges()).toBe(0);
      ctx.advance(1);
      expect(ctx.nudges()).toBe(1);
    });

    it("treats a cancelled touch as lifted", () => {
      const ctx = setup({ homeScreenApp: true });
      desynced(ctx);
      ctx.win.fire("touchstart", { touches: { length: 1 } });
      ctx.win.fire("touchcancel", { touches: { length: 0 } });
      ctx.advance(120);
      expect(ctx.nudges()).toBe(1);
    });

    it("is nudged once per keyboard rise, however long the state stays", () => {
      const ctx = setup({ homeScreenApp: true });
      desynced(ctx);
      ctx.advance(120);
      for (let i = 0; i < 4; i += 1) {
        ctx.viewport.fire("scroll");
        ctx.flush();
        ctx.advance(120);
      }
      expect(ctx.nudges()).toBe(1);
    });

    it("is nudged again at the next rise", () => {
      const ctx = setup({ homeScreenApp: true });
      desynced(ctx);
      ctx.advance(120);
      ctx.keyboardUp(852, 0);
      desynced(ctx);
      ctx.advance(120);
      expect(ctx.nudges()).toBe(2);
    });

    it("is left alone while any of several fingers is down", () => {
      const ctx = setup({ homeScreenApp: true });
      desynced(ctx);
      ctx.win.fire("touchstart", { touches: { length: 1 } });
      ctx.win.fire("touchstart", { touches: { length: 2 } });
      ctx.win.fire("touchend", { touches: { length: 1 } });
      ctx.advance(1000);
      expect(ctx.nudges()).toBe(0);
      ctx.win.fire("touchend", { touches: { length: 0 } });
      ctx.advance(120);
      expect(ctx.nudges()).toBe(1);
    });

    it("is not nudged again when the state clears and comes back within the same rise", () => {
      const ctx = setup({ homeScreenApp: true });
      desynced(ctx);
      ctx.advance(120);
      ctx.win.scrollY = 310;
      ctx.viewport.offsetTop = 310;
      ctx.viewport.fire("scroll");
      ctx.flush();
      ctx.advance(120);
      ctx.viewport.offsetTop = 251;
      ctx.viewport.fire("scroll");
      ctx.flush();
      ctx.advance(120);
      expect(ctx.nudges()).toBe(1);
    });

    it("moves the scroll 1px up and puts it back on the next frame", () => {
      const ctx = setup({ homeScreenApp: true });
      desynced(ctx);
      ctx.advance(120);
      expect(ctx.scrolls).toEqual([309]);
      ctx.flush();
      expect(ctx.scrolls).toEqual([309, 310]);
    });

    it("puts the scroll back at once when it stops between the two", () => {
      const ctx = setup({ homeScreenApp: true });
      desynced(ctx);
      ctx.advance(120);
      ctx.stop();
      expect(ctx.scrolls).toEqual([309, 310]);
      ctx.flush();
      expect(ctx.scrolls).toEqual([309, 310]);
    });

    it("stops with the watcher", () => {
      const ctx = setup({ homeScreenApp: true });
      desynced(ctx);
      ctx.stop();
      ctx.advance(1000);
      expect(ctx.nudges()).toBe(0);
      ctx.win.fire("touchend", { touches: { length: 0 } });
      ctx.doc.fire("selectionchange");
      ctx.advance(1000);
      expect(ctx.nudges()).toBe(0);
    });
  });

  describe("the part of the screen the keyboard leaves free", () => {
    it("is handed to the reveal in the coordinates of the page's own rects", () => {
      // iOS reports rects relative to the screen: the frame's top edge sits at -offsetTop.
      const ctx = setup();
      ctx.doc.activeElement = TEXTAREA;
      ctx.heights.frame = 793;
      ctx.tops.frame = -310;
      ctx.keyboardUp(483, 310);
      ctx.flush();
      expect(ctx.reveal).toHaveBeenCalledWith({ top: 0, bottom: 483 });
    });

    it("starts at the pan where rects follow the layout viewport", () => {
      const ctx = setup();
      ctx.doc.activeElement = TEXTAREA;
      ctx.keyboardUp(483, 250);
      ctx.flush();
      expect(ctx.reveal).toHaveBeenCalledWith({ top: 250, bottom: 733 });
    });
  });
});
