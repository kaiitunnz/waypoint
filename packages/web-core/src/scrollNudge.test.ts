import { describe, expect, it } from "vitest";

import type { Listenable } from "./keyboardInset";
import { createScrollNudge, scrollIsBelowOffset, type ScrollNudgeWindow } from "./scrollNudge";

function target() {
  const events = new EventTarget();
  return {
    addEventListener: (type: string, listener: (event: Event) => void) => events.addEventListener(type, listener),
    removeEventListener: (type: string, listener: (event: Event) => void) => events.removeEventListener(type, listener),
    fire: (type: string, props: object = {}) => events.dispatchEvent(Object.assign(new Event(type), props)),
  };
}

const finger = (count: number) => ({ touches: { length: count } });

// A rise that left the offset 59 below where the scroll position says the page is: scroll 310, offset 251.
function setup() {
  let now = 0;
  let next = 1;
  const timers = new Map<number, { at: number; callback: () => void }>();
  const frames = new Map<number, () => void>();
  const scrolls: number[] = [];
  const state = { offset: 251 };
  const win = Object.assign(target(), {
    scrollY: 310,
    scrollTo: (_x: number, y: number) => {
      scrolls.push(y);
      win.scrollY = y;
    },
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
  const doc = target();
  const nudge = createScrollNudge({ win: win as unknown as ScrollNudgeWindow, doc: doc as unknown as Listenable, offsetTop: () => state.offset });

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
  const flush = () => [...frames].forEach(([handle, callback]) => (frames.delete(handle), callback()));
  // A nudge moves the scroll from 310 to 309.
  const nudges = () => scrolls.filter((y) => y === 309).length;
  return { win, doc, state, nudge, advance, flush, scrolls, nudges, timers };
}

describe("scrollIsBelowOffset", () => {
  it("is true once the scroll position lies the tolerance or more below the offset", () => {
    expect(scrollIsBelowOffset(310, 251)).toBe(true);
    expect(scrollIsBelowOffset(310, 302)).toBe(true);
  });

  it("rounds the gap, since iOS reports fractional offsets", () => {
    expect(scrollIsBelowOffset(310, 302.4)).toBe(true);
    expect(scrollIsBelowOffset(310, 302.6)).toBe(false);
  });

  it("is false when they agree, the scroll is above the offset, or the gap is rounding", () => {
    expect(scrollIsBelowOffset(310, 310)).toBe(false);
    expect(scrollIsBelowOffset(251, 310)).toBe(false);
    expect(scrollIsBelowOffset(310, 304)).toBe(false);
  });
});

describe("createScrollNudge", () => {
  it("nudges once the keyboard has been up and the page quiet for 120 ms", () => {
    const { nudge, advance, nudges } = setup();
    nudge.check(true);
    advance(119);
    expect(nudges()).toBe(0);
    advance(1);
    expect(nudges()).toBe(1);
  });

  it("does nothing on a good rise, where the scroll and the offset agree", () => {
    const { nudge, state, advance, nudges } = setup();
    state.offset = 310;
    nudge.check(true);
    advance(1000);
    expect(nudges()).toBe(0);
  });

  it("measures when the wait ends, not when it began", () => {
    const { nudge, state, advance, nudges } = setup();
    nudge.check(true);
    state.offset = 310;
    advance(1000);
    expect(nudges()).toBe(0);
  });

  it("does nothing with the keyboard closed", () => {
    const { nudge, advance, nudges } = setup();
    nudge.check(false);
    advance(1000);
    expect(nudges()).toBe(0);
  });

  it("waits again after every reading", () => {
    const { nudge, advance, nudges } = setup();
    nudge.check(true);
    advance(100);
    nudge.check(true);
    advance(100);
    expect(nudges()).toBe(0);
    advance(20);
    expect(nudges()).toBe(1);
  });

  it("waits again after the selection changes", () => {
    const { nudge, doc, advance, nudges } = setup();
    nudge.check(true);
    advance(100);
    doc.fire("selectionchange");
    advance(100);
    expect(nudges()).toBe(0);
    advance(20);
    expect(nudges()).toBe(1);
  });

  it("is left alone while any finger is down, and nudges once the last is lifted and the wait is over", () => {
    const { nudge, win, advance, nudges } = setup();
    nudge.check(true);
    win.fire("touchstart", finger(1));
    win.fire("touchstart", finger(2));
    win.fire("touchend", finger(1));
    advance(1000);
    expect(nudges()).toBe(0);
    win.fire("touchend", finger(0));
    advance(119);
    expect(nudges()).toBe(0);
    advance(1);
    expect(nudges()).toBe(1);
  });

  it("counts a cancelled touch as lifted", () => {
    const { nudge, win, advance, nudges } = setup();
    nudge.check(true);
    win.fire("touchstart", finger(1));
    win.fire("touchcancel", finger(0));
    advance(120);
    expect(nudges()).toBe(1);
  });

  it("nudges once per rise, even when the state clears and comes back", () => {
    const { nudge, win, state, advance, nudges } = setup();
    nudge.check(true);
    advance(120);
    win.scrollY = 310;
    state.offset = 310;
    nudge.check(true);
    advance(120);
    state.offset = 251;
    nudge.check(true);
    advance(120);
    expect(nudges()).toBe(1);
  });

  it("nudges again at the next rise", () => {
    const { nudge, win, advance, flush, nudges } = setup();
    nudge.check(true);
    advance(120);
    flush();
    nudge.check(false);
    win.scrollY = 310;
    nudge.check(true);
    advance(120);
    expect(nudges()).toBe(2);
  });

  it("moves the scroll 1px up and puts it back on the next frame", () => {
    const { nudge, advance, flush, scrolls } = setup();
    nudge.check(true);
    advance(120);
    expect(scrolls).toEqual([309]);
    flush();
    expect(scrolls).toEqual([309, 310]);
  });

  describe("disposing", () => {
    it("cancels a pending wait and stops listening", () => {
      const { nudge, win, doc, advance, nudges, timers } = setup();
      nudge.check(true);
      nudge.dispose();
      expect(timers.size).toBe(0);
      win.fire("touchend", finger(0));
      doc.fire("selectionchange");
      advance(1000);
      expect(nudges()).toBe(0);
    });

    it("puts the scroll back at once when it stops between the two moves", () => {
      const { nudge, advance, flush, scrolls } = setup();
      nudge.check(true);
      advance(120);
      nudge.dispose();
      expect(scrolls).toEqual([309, 310]);
      flush();
      expect(scrolls).toEqual([309, 310]);
    });
  });
});
