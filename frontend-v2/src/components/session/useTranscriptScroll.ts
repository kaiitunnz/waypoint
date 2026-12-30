"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import { arrivedUnder, FOLLOWING, moved, regained, scrolled, sent, settled, toggled, uncovered, type CoveredView, type Follow } from "@waypoint/web-core/session/follow";
import type { TranscriptTurn } from "@waypoint/web-core/session/turns";

// How many turns in view are remembered, so one that is replaced or hidden leaves another to hold by.
const ANCHORS = 6;

const fromEnd = (el: Element) => el.scrollHeight - el.clientHeight - el.scrollTop;

// How long after a cover lifts the saved place is reapplied while the view regains its height.
const RESTORE_MS = 1500;

// An element in view, a turn or a part of one, and how far below the top edge it sat.
interface Anchor {
  element: Element;
  offset: number;
}

// The first part of `turn` that starts in view, else the turn. A turn may be many screens tall, too
// coarse to keep a place by while it reflows. Marks and icons come and go, so none is taken.
function partIn(turn: Element, edge: number): Anchor {
  const parts = document.createTreeWalker(turn, NodeFilter.SHOW_ELEMENT, (node) => {
    if ((node as Element).ariaHidden === "true") return NodeFilter.FILTER_REJECT;
    const box = (node as Element).getBoundingClientRect();
    // What has no box of its own, and what the top edge cuts, may hold a part that starts in view.
    if (box.height === 0) return NodeFilter.FILTER_SKIP;
    if (box.bottom <= edge) return NodeFilter.FILTER_REJECT;
    return box.top < edge ? NodeFilter.FILTER_SKIP : NodeFilter.FILTER_ACCEPT;
  });
  const element = (parts.nextNode() as Element | null) ?? turn;
  return { element, offset: element.getBoundingClientRect().top - edge };
}

interface ViewSize {
  width: number;
  height: number;
}

const sizeOf = (el: Element): ViewSize => ({ width: el.clientWidth, height: el.clientHeight });

const resizedFrom = (el: Element, size: ViewSize) => el.clientWidth !== size.width || el.clientHeight !== size.height;

const offsetIn = (element: Element, edge: number) => element.getBoundingClientRect().top - edge;

// Still where it was taken, so it stays the one to hold by: a view turned and turned back returns to it.
const stayed = (anchor: Anchor, edge: number) => anchor.element.isConnected && Math.abs(offsetIn(anchor.element, edge) - anchor.offset) < 1;

// Moves the view so the first anchor still there sits where it was. False where none is.
function holdBy(el: Element, anchors: Anchor[]): boolean {
  const anchor = anchors.find((candidate) => candidate.element.isConnected && candidate.element.getClientRects().length > 0);
  if (!anchor) return false;
  const shift = anchor.element.getBoundingClientRect().top - el.getBoundingClientRect().top - anchor.offset;
  if (shift !== 0) el.scrollTop += shift;
  return true;
}

type SavedView = CoveredView & { anchors: Anchor[]; width: number };

// A held view goes back by what was in it, as older turns may have landed above. One that follows, or
// whose anchors were all replaced, keeps its distance from the end, which a page above leaves alone.
const putBack = (el: Element, view: SavedView) => {
  if (view.follow.following || !holdBy(el, view.anchors)) el.scrollTop = el.scrollHeight - el.clientHeight - view.gap;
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
  // What was in view, as last laid out: the first part that starts there, then the turns. The scroller's
  // height and offset back them up for when none survives, as a merged first turn does not.
  const placed = useRef<{ anchors: Anchor[]; height: number; top: number } | null>(null);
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
    const edge = view.getBoundingClientRect().top;
    let low = 0;
    let high = rows?.length ?? 0;
    while (rows && low < high) {
      const mid = (low + high) >> 1;
      if (rows[mid].getBoundingClientRect().bottom > edge) high = mid;
      else low = mid + 1;
    }
    const shown: Anchor[] = [];
    for (let index = low; rows && index < rows.length && shown.length < ANCHORS; index += 1) {
      const offset = rows[index].getBoundingClientRect().top - edge;
      if (offset > view.clientHeight) break;
      shown.push({ element: rows[index], offset });
    }
    const last = placed.current?.anchors[0];
    if (shown.length > 0) shown.unshift(last && stayed(last, edge) ? last : partIn(shown[0].element, edge));
    placed.current = { anchors: shown, height: view.scrollHeight, top: view.scrollTop };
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
      const anchors = placed.current?.anchors ?? [];
      under.current = { follow: follow.current, gap: fromEnd(el), height: el.clientHeight, width: el.clientWidth, messages: messagesHeight, anchors };
      return;
    }
    const before = under.current;
    under.current = null;
    if (!before) return;
    setFollow(before.follow);
    const move = uncovered(before, el.clientHeight, messagesHeight);
    // Nothing else reports what changed under the cover.
    if (move === "leave") {
      // A screen turned under the cover has reflowed around what the view held.
      if (el.clientWidth !== before.width) holdBy(el, before.anchors);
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
      const resized = size.current !== null && resizedFrom(el, size.current);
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
        if (resized && placed.current && holdBy(el, placed.current.anchors)) setFollow(moved(follow.current, el.scrollTop));
        // Held short of the end, content arriving below raises "Jump to latest".
        if (follow.current.hold) setAway(fromEnd(el) > 1);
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
