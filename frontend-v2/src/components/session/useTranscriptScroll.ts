"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import { FOLLOWING, moved, scrolled, sent, settled, toggled, type Follow } from "@waypoint/web-core/session/follow";
import type { TranscriptTurn } from "@waypoint/web-core/session/turns";

// How many turns in view are remembered, so one that is replaced or hidden leaves another to hold by.
const ANCHORS = 6;

const fromEnd = (el: Element) => el.scrollHeight - el.clientHeight - el.scrollTop;

// How long after a cover lifts its scroll position is put back as the view takes its height again.
const RESTORE_MS = 1500;

// Where a view sat: its offset from the top and from the end, and the heights of it and its messages.
interface Place {
  follow: Follow;
  top: number;
  gap: number;
  height: number;
  messages: number;
}

// A followed view goes back as far from the end as it was, a held one to the same offset.
function putBack(el: Element, place: Place) {
  el.scrollTop = place.follow.following ? el.scrollHeight - el.clientHeight - place.gap : place.top;
}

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
  // The turns in view and how far below the top edge each sat, as last laid out. The scroller's
  // height and offset back them up for when none survives, as a merged first turn does not.
  const placed = useRef<{ anchors: { turn: Element; offset: number }[]; height: number; top: number } | null>(null);
  const firstKey = useRef<string | null>(null);
  const jumped = useRef(jumps);
  const [away, setAway] = useState(false);
  const coveredRef = useRef(covered);
  // Where the view sat when it was covered.
  const under = useRef<Place | null>(null);
  // That place, until the view has its height back.
  const restore = useRef<Place | null>(null);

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
    const anchors: { turn: Element; offset: number }[] = [];
    for (let index = low; rows && index < rows.length && anchors.length < ANCHORS; index += 1) {
      const offset = rows[index].getBoundingClientRect().top - edge;
      if (offset > view.clientHeight) break;
      anchors.push({ turn: rows[index], offset });
    }
    placed.current = { anchors, height: view.scrollHeight, top: view.scrollTop };
  }, []);

  const onScroll = useCallback(() => {
    const el = scroller.current;
    if (!el || coveredRef.current || restore.current) return;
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

  // Layout effects run before the cover takes the focus, so this reads the view as it was.
  useLayoutEffect(() => {
    const el = scroller.current;
    coveredRef.current = covered;
    if (!el) return;
    if (covered) {
      restore.current = null;
      under.current = { follow: follow.current, top: el.scrollTop, gap: fromEnd(el), height: el.clientHeight, messages: messages.current?.offsetHeight ?? 0 };
      return;
    }
    const before = under.current;
    under.current = null;
    if (!before) return;
    setFollow(before.follow);
    const changed = messages.current?.offsetHeight !== before.messages;
    const grown = el.clientHeight > before.height + 1;
    // A followed view goes to what arrived under the cover, which nothing else reports.
    if (changed && before.follow.following) {
      el.scrollTop = el.scrollHeight;
      return;
    }
    // Over changed messages, a held view that kept its height is where its turns hold it.
    if (changed && !grown) return;
    // The view may have been resized or clamped under the cover.
    putBack(el, before);
    if (!grown) return;
    restore.current = before;
    const drop = () => {
      restore.current = null;
      setAway(!follow.current.following && fromEnd(el) > 1);
    };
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
  }, [covered, setFollow]);

  // New content: follow the end, else keep the turn in view where it was.
  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el) return;
    if (jumps !== jumped.current) {
      jumped.current = jumps;
      setFollow(FOLLOWING);
      setAway(false);
      // A place held under a cover, or still being restored, goes with it.
      restore.current = null;
      if (under.current) under.current = { ...under.current, follow: FOLLOWING, gap: 0 };
    }
    const head = turns[0]?.key ?? null;
    const before = placed.current;
    const anchor = before?.anchors.find((candidate) => candidate.turn.isConnected);
    if (follow.current.following) {
      el.scrollTop = el.scrollHeight;
    } else if (anchor) {
      const shift = anchor.turn.getBoundingClientRect().top - el.getBoundingClientRect().top - anchor.offset;
      if (shift !== 0) el.scrollTop += shift;
    } else if (before && firstKey.current !== null && head !== firstKey.current) {
      el.scrollTop = before.top + (el.scrollHeight - before.height);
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
  // the composer grows, keeps the end in view while following.
  useEffect(() => {
    const el = scroller.current;
    const node = content.current;
    if (!el || !node || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      if (coveredRef.current) return;
      const back = restore.current;
      if (back && !(back.follow.following && messages.current?.offsetHeight !== back.messages)) {
        putBack(el, back);
        // The keyboard is back, or never left.
        if (el.clientHeight <= back.height + 1) {
          restore.current = null;
          setAway(!follow.current.following && fromEnd(el) > 1);
          remember();
        }
        return;
      }
      restore.current = null;
      if (follow.current.following) el.scrollTop = el.scrollHeight;
      // Held short of the end, content arriving below raises "Jump to latest".
      else if (follow.current.hold) setAway(fromEnd(el) > 1);
      remember();
    });
    observer.observe(node);
    observer.observe(el);
    return () => observer.disconnect();
  }, [remember]);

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
