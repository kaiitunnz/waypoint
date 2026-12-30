"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import { arrivedUnder, FOLLOWING, moved, regained, resized, scrolled, sent, settled, toggled, uncovered, type CoveredView, type Follow } from "@waypoint/web-core/session/follow";
import type { TranscriptTurn } from "@waypoint/web-core/session/turns";

// How many turns in view are remembered, so one that is replaced or hidden leaves another to hold by.
const ANCHORS = 6;

const fromEnd = (el: Element) => el.scrollHeight - el.clientHeight - el.scrollTop;

// How long after a cover lifts the saved place is reapplied while the view regains its height.
const RESTORE_MS = 1500;

// An element in view, a turn or a part of one, and how far below the top of what shows it sat.
interface Anchor {
  element: Element;
  offset: number;
}

// The session bar floats over the view's top padding, which a turned iPhone changes by its inset.
const edgeOf = (view: Element) => view.getBoundingClientRect().top + (parseFloat(getComputedStyle(view).paddingTop) || 0);

const offsetIn = (element: Element, edge: number) => element.getBoundingClientRect().top - edge;

// The first part of a turn in view that starts where it shows, or null. A turn may be many screens tall,
// too coarse to keep a place by while it reflows. Marks and icons come and go, and an empty spacer moves as a
// reply streams in before it, so none is taken.
function partIn(turns: Anchor[], view: Element): Anchor | null {
  const box = view.getBoundingClientRect();
  const edge = edgeOf(view);
  for (const turn of turns) {
    const parts = document.createTreeWalker(turn.element, NodeFilter.SHOW_ELEMENT, (node) => {
      const part = node as Element;
      if (part.ariaHidden === "true" || (part.childElementCount === 0 && !part.textContent)) return NodeFilter.FILTER_REJECT;
      const shape = part.getBoundingClientRect();
      // What has no box of its own, and what the top edge cuts, may hold a part that starts in view.
      if (shape.height === 0) return NodeFilter.FILTER_SKIP;
      if (shape.bottom <= edge || shape.top >= box.bottom) return NodeFilter.FILTER_REJECT;
      return shape.top < edge ? NodeFilter.FILTER_SKIP : NodeFilter.FILTER_ACCEPT;
    });
    const element = parts.nextNode() as Element | null;
    if (element) return { element, offset: offsetIn(element, edge) };
  }
  return null;
}

interface ViewSize {
  width: number;
  height: number;
}

const sizeOf = (el: Element): ViewSize => ({ width: el.clientWidth, height: el.clientHeight });

const resizedFrom = (el: Element, size: ViewSize) => el.clientWidth !== size.width || el.clientHeight !== size.height;

// Still where it was taken, and in view, so it stays the part to hold by: a view turned and turned back
// returns to it.
function stayed(anchor: Anchor, view: Element): boolean {
  const edge = edgeOf(view);
  return anchor.element.isConnected && edge + anchor.offset < view.getBoundingClientRect().bottom && Math.abs(offsetIn(anchor.element, edge) - anchor.offset) < 1;
}

// Moves the view so the first anchor still there sits where it was. False where none is.
function holdBy(el: Element, anchors: Anchor[]): boolean {
  const anchor = anchors.find((candidate) => candidate.element.isConnected && candidate.element.getClientRects().length > 0);
  if (!anchor) return false;
  const shift = offsetIn(anchor.element, edgeOf(el)) - anchor.offset;
  if (shift !== 0) el.scrollTop += shift;
  return true;
}

// What was in view: its turns, and the first part that starts there.
interface Placed {
  anchors: Anchor[];
  part: Anchor | null;
}

// A resize reflows inside the turns, so the part holds the place first. New content is held by the turns
// alone: a part of a reply that is streaming in moves as the reply grows.
const holdThroughResize = (el: Element, { part, anchors }: Placed) => holdBy(el, part ? [part, ...anchors] : anchors);

type SavedView = CoveredView & Placed & { width: number };

// A held view goes back by what was in it, as older turns may have landed above. One that follows, or
// whose anchors were all replaced, keeps its distance from the end, which a page above leaves alone.
const putBack = (el: Element, view: SavedView) => {
  if (view.follow.following || !holdThroughResize(el, view)) el.scrollTop = el.scrollHeight - el.clientHeight - view.gap;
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
export function useTranscriptScroll(turns: TranscriptTurn[], pendingCount: number, { covered, jumps, onFollow }: ScrollOptions) {
  const scroller = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  // `content` stretches to the view, so the messages' own height says whether they changed.
  const messages = useRef<HTMLDivElement>(null);
  const log = useRef<HTMLDivElement>(null);
  const follow = useRef(FOLLOWING);
  const sends = useRef(pendingCount);
  // What was in view, as last laid out. The scroller's height and offset back it up for when none of it
  // survives, as a merged first turn does not.
  const placed = useRef<(Placed & { height: number; top: number }) | null>(null);
  // The view's size as last observed.
  const size = useRef<ViewSize | null>(null);
  const firstKey = useRef<string | null>(null);
  const jumped = useRef(jumps);
  const [away, setAway] = useState(false);
  // The view as it was covered, while it is.
  const under = useRef<SavedView | null>(null);
  // That view, once uncovered, until it has its height back.
  const restore = useRef<SavedView | null>(null);

  const setFollow = useCallback(
    (next: Follow) => {
      const changed = next.following !== follow.current.following;
      follow.current = next;
      if (changed) onFollow(next.following);
    },
    [onFollow],
  );
  // A transcript that is not on screen holds no place.
  useEffect(() => () => onFollow(true), [onFollow]);

  const remember = useCallback(() => {
    const view = scroller.current;
    const rows = log.current?.children;
    if (!view) return;
    const top = view.getBoundingClientRect().top;
    const edge = edgeOf(view);
    let low = 0;
    let high = rows?.length ?? 0;
    while (rows && low < high) {
      const mid = (low + high) >> 1;
      if (rows[mid].getBoundingClientRect().bottom > top) high = mid;
      else low = mid + 1;
    }
    const anchors: Anchor[] = [];
    for (let index = low; rows && index < rows.length && anchors.length < ANCHORS; index += 1) {
      const row = rows[index].getBoundingClientRect();
      if (row.top - top > view.clientHeight) break;
      anchors.push({ element: rows[index], offset: row.top - edge });
    }
    const last = placed.current?.part;
    const part = last && stayed(last, view) ? last : partIn(anchors, view);
    placed.current = { anchors, part, height: view.scrollHeight, top: view.scrollTop };
  }, []);

  const onScroll = useCallback(() => {
    const el = scroller.current;
    if (!el || under.current || restore.current) return;
    // A scroll that comes with a resize is the browser's own, and the observer puts the view back.
    if (size.current && resizedFrom(el, size.current)) return;
    const next = scrolled(follow.current, el.scrollTop, fromEnd(el));
    if (next !== follow.current) {
      setFollow(next);
      setAway(!next.following);
    }
    remember();
  }, [remember, setFollow]);

  // Call before a fold changes size. Opening one leaves the view where it is; closing
  // one also keeps `toggle` where the person pressed it.
  const hold = useCallback(
    (toggle: Element, closing: boolean) => {
      const el = scroller.current;
      if (!el) return;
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
    [remember, setFollow],
  );

  const endRestore = useCallback((el: Element) => {
    restore.current = null;
    setAway(!follow.current.following && fromEnd(el) > 1);
  }, []);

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
      // A screen turned or a window resized under the cover has reflowed around what the view held.
      if (resizedFrom(el, before)) holdThroughResize(el, before);
      setFollow(moved(follow.current, el.scrollTop));
      endRestore(el);
      remember();
      return;
    }
    if (move === "end") {
      el.scrollTop = el.scrollHeight;
      return;
    }
    // The view may have been resized or clamped under the cover.
    putBack(el, before);
    setFollow(moved(follow.current, el.scrollTop));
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
    if (jumps !== jumped.current) {
      jumped.current = jumps;
      setFollow(FOLLOWING);
      setAway(false);
      // A jump overrides the place saved under a cover or still being restored.
      restore.current = null;
      if (under.current) under.current = { ...under.current, follow: FOLLOWING, gap: 0 };
    }
    const head = turns[0]?.key ?? null;
    const before = placed.current;
    if (follow.current.following) {
      el.scrollTop = el.scrollHeight;
    } else if (before) {
      const held = holdBy(el, before.anchors);
      if (!held && firstKey.current !== null && head !== firstKey.current) el.scrollTop = before.top + (el.scrollHeight - before.height);
    }
    setFollow(moved(follow.current, el.scrollTop));
    firstKey.current = head;
    remember();
  }, [turns, jumps, remember, setFollow]);

  useLayoutEffect(() => {
    const el = scroller.current;
    const added = pendingCount > sends.current;
    sends.current = pendingCount;
    if (!el || !added) return;
    const next = sent(follow.current);
    if (next === follow.current) return;
    setFollow(next);
    el.scrollTop = el.scrollHeight;
  }, [pendingCount, setFollow]);

  // Content that grows after layout (markdown, math, images), or a view that shrinks as
  // the composer grows, keeps the end in view while following. A view that changes size, as a turned
  // phone does, otherwise keeps what was at its top there.
  useEffect(() => {
    const el = scroller.current;
    const node = content.current;
    if (!el || !node || typeof ResizeObserver === "undefined") return;
    size.current = sizeOf(el);
    const observer = new ResizeObserver(() => {
      const sizeChanged = size.current !== null && resizedFrom(el, size.current);
      size.current = sizeOf(el);
      if (under.current) return;
      const back = restore.current;
      if (back && !arrivedUnder(back, messages.current?.offsetHeight ?? 0)) {
        putBack(el, back);
        setFollow(moved(follow.current, el.scrollTop));
        // The keyboard is back, or never left.
        if (regained(back, el.clientHeight)) {
          endRestore(el);
          remember();
        }
        return;
      }
      restore.current = null;
      if (follow.current.following) {
        el.scrollTop = el.scrollHeight;
      } else {
        if (sizeChanged && placed.current) {
          // Whether the resize moved the view itself, before it is put back.
          const shifted = el.scrollTop !== placed.current.top;
          if (holdThroughResize(el, placed.current)) setFollow(moved(follow.current, el.scrollTop));
          setFollow(resized(follow.current, shifted, fromEnd(el)));
        }
        // Held short of the end, content arriving below raises "Jump to latest".
        if (follow.current.following) setAway(false);
        else if (follow.current.hold) setAway(fromEnd(el) > 1);
      }
      remember();
    });
    observer.observe(node);
    observer.observe(el);
    return () => observer.disconnect();
  }, [remember, endRestore, setFollow]);

  const jumpToEnd = useCallback(() => {
    restore.current = null;
    follow.current = { ...follow.current, hold: null };
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: reduced ? "auto" : "smooth" });
  }, []);

  // Brings an element into view and stops following the end, as a scroll of the person's would.
  const reveal = useCallback(
    (target: Element) => {
      const el = scroller.current;
      if (!el) return;
      restore.current = null;
      setFollow({ following: false, hold: null });
      target.scrollIntoView({ block: "center" });
      setAway(fromEnd(el) > 1);
      remember();
    },
    [remember, setFollow],
  );

  return { scroller, content, messages, log, away, onScroll, hold, jumpToEnd, reveal };
}
