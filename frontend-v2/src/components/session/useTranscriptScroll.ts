"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import { arrivedUnder, FOLLOWING, moved, regained, resized, revealed, scrolled, sent, settled, toggled, uncovered, type CoveredView, type Extent, type Follow } from "@waypoint/web-core/session/follow";
import type { TranscriptTurn } from "@waypoint/web-core/session/turns";

// How many turns in view are remembered, so one that is replaced or hidden leaves another to hold by.
const ANCHORS = 6;

const fromEnd = (el: Element) => el.scrollHeight - el.clientHeight - el.scrollTop;

const extentOf = (el: Element): Extent => ({ top: el.scrollTop, height: el.scrollHeight, view: el.clientHeight });

// How long after a cover lifts the saved place is reapplied while the view regains its height.
const RESTORE_MS = 1500;

// Longer than one aim of a jump takes to arrive.
const JUMP_MS = 2000;

// Whether a jump last aimed at `jumpedAt` may still be on its way.
const onItsWay = (jumpedAt: number) => performance.now() - jumpedAt < JUMP_MS;

function scrollToEnd(el: Element) {
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  el.scrollTo({ top: el.scrollHeight, behavior: reduced ? "auto" : "smooth" });
}

// How long a pin to the end waits after input that may move the view up. WebKit scrolls off the main thread, and
// a pin that runs before the move is reported undoes it.
const HANDS_ON_MS = 150;

const scrollsUp = (event: KeyboardEvent) => event.key === "ArrowUp" || event.key === "PageUp" || event.key === "Home" || (event.key === " " && event.shiftKey);

// Past this many siblings, as a long diff's lines, those out of view are skipped unread. A shorter list is read
// whole, since it may place a button over what comes before it.
const LONG_LIST = 32;

// An element in view, a turn or a part of one, and how far below the top of what shows it sat.
interface Anchor {
  element: Element;
  offset: number;
  // Set on a part the top edge cuts: its height then, so the same share of it stays above as it reflows. A long
  // paragraph is far shorter in a wider view, where its top held in place would be past its end.
  height?: number;
}

// The session bar floats over the view's top padding, which a turned iPhone changes by its inset.
const edgeOf = (view: Element) => view.getBoundingClientRect().top + (parseFloat(getComputedStyle(view).paddingTop) || 0);

// How far the anchor's element is from where it belongs below `edge`.
function offBy({ element, offset, height }: Anchor, edge: number): number {
  const shape = element.getBoundingClientRect();
  return shape.top - edge - offset * (height ? shape.height / height : 1);
}

// The index of the first of `items`, laid out one under another, that ends below `edge`.
function firstEndingBelow(items: HTMLCollection, edge: number): number {
  let low = 0;
  let high = items.length;
  while (low < high) {
    const mid = (low + high) >> 1;
    if (items[mid].getBoundingClientRect().bottom > edge) high = mid;
    else low = mid + 1;
  }
  return low;
}

// The children of `parent` that may show between `edge` and `bottom`.
function shownIn(parent: Element, edge: number, bottom: number): Iterable<Element> {
  const { children } = parent;
  if (children.length <= LONG_LIST) return children;
  const shown: Element[] = [];
  for (let index = firstEndingBelow(children, edge); index < children.length && children[index].getBoundingClientRect().top < bottom; index += 1) shown.push(children[index]);
  return shown;
}

// The first element of a turn in view that starts where it shows; where none does, as within a long code block,
// the innermost one the top edge cuts. A turn may be many screens tall, too coarse to keep a place by while it
// reflows. Marks and icons come and go, and an empty spacer moves as a reply streams in before it, so none is
// taken.
function partIn(turns: Anchor[], view: Element): Anchor | null {
  const { bottom } = view.getBoundingClientRect();
  const edge = edgeOf(view);
  // Widened, as the compiler does not see the assignment below.
  let cut = null as Element | null;
  const startingUnder = (parent: Element): Element | null => {
    for (const part of shownIn(parent, edge, bottom)) {
      if (part.ariaHidden === "true" || (part.childElementCount === 0 && !part.textContent)) continue;
      const shape = part.getBoundingClientRect();
      // What has no box of its own, and what the top edge cuts, may hold a part that starts in view.
      if (shape.height > 0) {
        if (shape.bottom <= edge || shape.top >= bottom) continue;
        if (shape.top >= edge) return part;
        if (!cut || cut.contains(part)) cut = part;
      }
      const inner = startingUnder(part);
      if (inner) return inner;
    }
    return null;
  };
  for (const turn of turns) {
    const element = startingUnder(turn.element);
    if (element) return { element, offset: element.getBoundingClientRect().top - edge };
  }
  if (!cut) return null;
  const shape = cut.getBoundingClientRect();
  return { element: cut, offset: shape.top - edge, height: shape.height };
}

// Only a change of width reflows the text. A change of height alone, as the keyboard or composer makes, leaves
// nothing to put back.
const reflowed = (el: Element, width: number) => el.clientWidth !== width;

// Still where it was taken, in view or not, so a view turned and turned back returns to it.
const stayed = (anchor: Anchor, view: Element) => anchor.element.isConnected && Math.abs(offBy(anchor, edgeOf(view))) < 1;

// Moves the view so the first anchor still there sits where it was. False where none is.
function holdBy(el: Element, anchors: Anchor[]): boolean {
  const anchor = anchors.find((candidate) => candidate.element.isConnected && candidate.element.getClientRects().length > 0);
  if (!anchor) return false;
  const shift = offBy(anchor, edgeOf(el));
  if (shift !== 0) el.scrollTop += shift;
  return true;
}

// What was in view: its turns, and the part its place is held by.
interface Placed {
  anchors: Anchor[];
  part: Anchor | null;
}

// A reflow moves things inside the turns, so the part holds the place first. New content is held by the turns
// alone: a part of a reply that is streaming in moves as the reply grows.
const holdThroughReflow = (el: Element, { part, anchors }: Placed) => holdBy(el, part ? [part, ...anchors] : anchors);

type SavedView = CoveredView & Placed & { width: number };

// A held view goes back by what was in it, as older turns may have landed above. One that follows, or
// whose anchors were all replaced, keeps its distance from the end, which a page above leaves alone.
const putBack = (el: Element, view: SavedView) => {
  const held = !view.follow.following && (reflowed(el, view.width) ? holdThroughReflow(el, view) : holdBy(el, view.anchors));
  if (!held) el.scrollTop = el.scrollHeight - el.clientHeight - view.gap;
};

interface ScrollOptions {
  // Something full-screen lies over the transcript. The keyboard it dismisses grows the view, which
  // scrolls on its own and must not move what is followed or where the view sits.
  covered: boolean;
  // A change sends the view back to the end, following.
  jumps: number;
  // Told when the view starts or stops following the end. Must be stable.
  onFollow: (following: boolean) => void;
}

// The transcript's scrolling: it follows the end while you are there, keeps its place
// when content lands above or a fold is toggled, and says when you are away from the end.
export function useTranscriptScroll(turns: TranscriptTurn[], sendCount: number, { covered, jumps, onFollow }: ScrollOptions) {
  const scroller = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  // `content` stretches to the view, so the messages' own height says whether they changed.
  const messages = useRef<HTMLDivElement>(null);
  const log = useRef<HTMLDivElement>(null);
  const follow = useRef(FOLLOWING);
  const sends = useRef(sendCount);
  // What was in view, as last laid out. The scroller's extent backs it up for when none of it
  // survives, as a merged first turn does not.
  const placed = useRef<(Placed & Extent) | null>(null);
  // The view's width as last observed.
  const width = useRef<number | null>(null);
  // When a jump on its way to the end was last aimed. A reflow would stop it short.
  const jumpedAt = useRef(-Infinity);
  // Set while the person's input may still be moving the view.
  const handsOn = useRef<number | null>(null);
  // The jump arrived, or the person took the view over.
  const endJump = useCallback(() => {
    jumpedAt.current = -Infinity;
  }, []);
  const firstKey = useRef<string | null>(null);
  const jumped = useRef(jumps);
  const [away, setAway] = useState(false);
  // The view as it was covered, while it is.
  const under = useRef<SavedView | null>(null);
  // That view, once uncovered, until it has its height back.
  const restore = useRef<SavedView | null>(null);

  // The browser's own scroll anchoring is off while following: as content above shrinks and a piece lands
  // below, it would move the view up, which reads as the person's scroll.
  const anchorByFollow = useCallback(() => {
    if (scroller.current) scroller.current.style.overflowAnchor = follow.current.following ? "none" : "";
  }, []);
  useLayoutEffect(anchorByFollow, [anchorByFollow]);

  const setFollow = useCallback(
    (next: Follow) => {
      const changed = next.following !== follow.current.following;
      follow.current = next;
      if (!changed) return;
      anchorByFollow();
      onFollow(next.following);
    },
    [onFollow, anchorByFollow],
  );
  // A transcript that is not on screen holds no place.
  useEffect(() => () => onFollow(true), [onFollow]);

  const remember = useCallback(() => {
    const view = scroller.current;
    const rows = log.current?.children;
    if (!view) return;
    const top = view.getBoundingClientRect().top;
    const edge = edgeOf(view);
    const anchors: Anchor[] = [];
    for (let index = rows ? firstEndingBelow(rows, top) : 0; rows && index < rows.length && anchors.length < ANCHORS; index += 1) {
      const row = rows[index].getBoundingClientRect();
      if (row.top - top > view.clientHeight) break;
      anchors.push({ element: rows[index], offset: row.top - edge });
    }
    // Nothing holds by a part while following, and finding one costs.
    let part: Anchor | null = null;
    if (!follow.current.following) {
      const last = placed.current?.part;
      part = last && stayed(last, view) ? last : partIn(anchors, view);
    }
    placed.current = { anchors, part, ...extentOf(view) };
  }, []);

  const onScroll = useCallback(() => {
    const el = scroller.current;
    if (!el || under.current || restore.current) return;
    // A scroll that comes with a reflow is the browser's own, and the observer puts the view back.
    if (width.current !== null && reflowed(el, width.current)) return;
    const next = placed.current ? scrolled(follow.current, extentOf(el), placed.current) : follow.current;
    if (next !== follow.current) {
      setFollow(next);
      setAway(!next.following);
    }
    // A jump only scrolls down, so a move back up is the person's.
    if (next.following || el.scrollTop < (placed.current?.top ?? 0)) endJump();
    remember();
  }, [remember, setFollow, endJump]);

  // Lets go for a move of the person's that no scroll event has reported yet, which a pin to the end would undo.
  const heed = useCallback(
    (el: Element) => {
      if (!placed.current || !follow.current.following) return;
      const next = scrolled(follow.current, extentOf(el), placed.current);
      if (next.following) return;
      setFollow(next);
      setAway(true);
    },
    [setFollow],
  );

  // Call before a fold changes size. Opening one leaves the view where it is; closing
  // one also keeps `toggle` where the person pressed it.
  const hold = useCallback(
    (toggle: Element, closing: boolean) => {
      const el = scroller.current;
      if (!el) return;
      endJump();
      const top = toggle.getBoundingClientRect().top;
      const next = toggled(follow.current, el.scrollTop);
      setFollow(next);
      // By the next frame the fold has laid out and any scroll it caused has been reported.
      requestAnimationFrame(() => {
        // A toggle that is gone or hidden has no position to keep.
        if (closing && toggle.getClientRects().length > 0) el.scrollTop += toggle.getBoundingClientRect().top - top;
        setFollow(settled(next, closing, el.scrollTop, fromEnd(el)));
        setAway(!follow.current.following && fromEnd(el) > 1);
        remember();
      });
    },
    [remember, setFollow, endJump],
  );

  const endRestore = useCallback(
    (el: Element) => {
      restore.current = null;
      setAway(!follow.current.following && fromEnd(el) > 1);
      remember();
    },
    [remember],
  );

  // Layout effects run before the cover takes the focus, so this reads the view as it was.
  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const messagesHeight = messages.current?.offsetHeight ?? 0;
    if (covered) {
      restore.current = null;
      remember();
      const { anchors, part } = placed.current ?? { anchors: [], part: null };
      under.current = { follow: follow.current, gap: fromEnd(el), height: el.clientHeight, width: el.clientWidth, messages: messagesHeight, anchors, part };
      return;
    }
    const before = under.current;
    under.current = null;
    if (!before) return;
    setFollow(before.follow);
    const move = uncovered(before, el.clientHeight, messagesHeight);
    // Nothing else reports what changed under the cover.
    if (move === "leave") {
      // A screen turned or a window narrowed under the cover has reflowed around what the view held.
      if (reflowed(el, before.width)) {
        holdThroughReflow(el, before);
        setFollow(resized(follow.current, false, el.scrollTop, fromEnd(el)));
      } else setFollow(moved(follow.current, el.scrollTop));
      endRestore(el);
      return;
    }
    if (move === "end") {
      el.scrollTop = el.scrollHeight;
      return;
    }
    // The view may have been resized or clamped under the cover.
    putBack(el, before);
    setFollow(moved(follow.current, el.scrollTop));
    remember();
    if (move === "back") return;
    restore.current = before;
    const drop = () => endRestore(el);
    const timer = window.setTimeout(drop, RESTORE_MS);
    // A scroll of the person's own takes over.
    el.addEventListener("touchstart", drop, { passive: true });
    el.addEventListener("wheel", drop, { passive: true });
    return () => {
      window.clearTimeout(timer);
      el.removeEventListener("touchstart", drop);
      el.removeEventListener("wheel", drop);
      restore.current = null;
    };
  }, [covered, setFollow, endRestore, remember]);

  // New content: follow the end, else keep the turn in view where it was.
  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const jumping = jumps !== jumped.current;
    if (jumping) {
      jumped.current = jumps;
      setFollow(FOLLOWING);
      setAway(false);
      // A jump overrides the place saved under a cover or still being restored.
      restore.current = null;
      if (under.current) under.current = { ...under.current, follow: FOLLOWING, gap: 0 };
    }
    const head = turns[0]?.key ?? null;
    const before = placed.current;
    // A piece can land between a change of width and the observer's call, laid out in the new width.
    const reflow = width.current !== null && reflowed(el, width.current);
    // Older turns that leave or land move the offset themselves.
    if (!jumping && !reflow && head === firstKey.current) heed(el);
    const aim = !follow.current.following && onItsWay(jumpedAt.current);
    if (follow.current.following) {
      if (jumping || handsOn.current === null) el.scrollTop = el.scrollHeight;
    } else if (aim) {
      // Holding the view would stop the jump, which goes on to the new end. Each new aim restarts the easing.
      jumpedAt.current = performance.now();
      scrollToEnd(el);
    } else if (before) {
      const shifted = el.scrollTop !== before.top;
      const held = reflow ? holdThroughReflow(el, before) : holdBy(el, before.anchors);
      if (!held && firstKey.current !== null && head !== firstKey.current) el.scrollTop = before.top + (el.scrollHeight - before.height);
      // The observer asks whether the reflow moved the view, and this move is not the reflow's.
      if (reflow && !shifted) before.top = el.scrollTop;
    }
    setFollow(moved(follow.current, el.scrollTop));
    firstKey.current = head;
    // What was taken before a reflow is what to hold by until the observer has put the view back. During a
    // jump the scroll events record, and recording here would hide from them a move back up.
    if (!reflow && !aim) remember();
  }, [turns, jumps, remember, setFollow, heed]);

  useLayoutEffect(() => {
    const el = scroller.current;
    const added = sendCount > sends.current;
    sends.current = sendCount;
    if (!el || !added) return;
    const next = sent(follow.current);
    if (next === follow.current) return;
    setFollow(next);
    // Nothing may scroll or resize after this to take "Jump to latest" down.
    setAway(false);
    el.scrollTop = el.scrollHeight;
  }, [sendCount, setFollow]);

  // Content that grows after layout (markdown, math, images), or a view that shrinks as
  // the composer grows, keeps the end in view while following. A view that changes width, as a turned
  // phone does, otherwise keeps what was at its top there.
  useEffect(() => {
    const el = scroller.current;
    const node = content.current;
    if (!el || !node || typeof ResizeObserver === "undefined") return;
    width.current = el.clientWidth;
    const observer = new ResizeObserver(() => {
      const reflow = width.current !== null && reflowed(el, width.current);
      width.current = el.clientWidth;
      if (under.current) return;
      const back = restore.current;
      if (back && !arrivedUnder(back, messages.current?.offsetHeight ?? 0)) {
        putBack(el, back);
        setFollow(moved(follow.current, el.scrollTop));
        // The keyboard is back, or never left.
        if (regained(back, el.clientHeight)) endRestore(el);
        else remember();
        return;
      }
      restore.current = null;
      if (reflow && onItsWay(jumpedAt.current)) setFollow(FOLLOWING);
      if (reflow && !follow.current.following && placed.current) {
        // Whether the reflow moved the view itself, before it is put back.
        const shifted = el.scrollTop !== placed.current.top;
        holdThroughReflow(el, placed.current);
        setFollow(resized(follow.current, shifted, el.scrollTop, fromEnd(el)));
      }
      if (!reflow) heed(el);
      if (follow.current.following && handsOn.current === null) el.scrollTop = el.scrollHeight;
      // Not following and short of the end, what is below raises "Jump to latest".
      setAway(!follow.current.following && fromEnd(el) > 1);
      remember();
    });
    observer.observe(node);
    observer.observe(el);
    // The input moved nothing, or nothing that let go: the end comes back into view.
    const release = () => {
      handsOn.current = null;
      if (under.current) return;
      heed(el);
      if (!follow.current.following) return;
      el.scrollTop = el.scrollHeight;
      remember();
    };
    const reach = () => {
      if (handsOn.current !== null) window.clearTimeout(handsOn.current);
      handsOn.current = window.setTimeout(release, HANDS_ON_MS);
    };
    const onWheel = (event: WheelEvent) => {
      endJump();
      if (event.deltaY < 0) reach();
    };
    const onKey = (event: KeyboardEvent) => {
      if (scrollsUp(event)) reach();
    };
    // A touch halts a jump without scrolling back.
    el.addEventListener("pointerdown", endJump, { passive: true });
    el.addEventListener("wheel", onWheel, { passive: true });
    el.addEventListener("touchmove", reach, { passive: true });
    // A key scrolls the transcript even while the page holds the focus.
    window.addEventListener("keydown", onKey);
    return () => {
      observer.disconnect();
      if (handsOn.current !== null) window.clearTimeout(handsOn.current);
      handsOn.current = null;
      el.removeEventListener("pointerdown", endJump);
      el.removeEventListener("wheel", onWheel);
      el.removeEventListener("touchmove", reach);
      window.removeEventListener("keydown", onKey);
    };
  }, [remember, endRestore, setFollow, endJump, heed]);

  const jumpToEnd = useCallback(() => {
    restore.current = null;
    jumpedAt.current = performance.now();
    follow.current = { ...follow.current, hold: null };
    if (scroller.current) scrollToEnd(scroller.current);
  }, []);

  // Brings an element into view, and stops following the end unless it lands there.
  const reveal = useCallback(
    (target: Element) => {
      const el = scroller.current;
      if (!el) return;
      restore.current = null;
      endJump();
      target.scrollIntoView({ block: "center" });
      setFollow(revealed(fromEnd(el)));
      setAway(!follow.current.following && fromEnd(el) > 1);
      remember();
    },
    [remember, setFollow, endJump],
  );

  return { scroller, content, messages, log, away, onScroll, hold, jumpToEnd, reveal };
}
