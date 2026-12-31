"use client";

import { useRef, useState, type CSSProperties, type MouseEvent, type PointerEvent } from "react";

import { useSwipeAction } from "@waypoint/web-core/hooks/useSwipeAction";
import { mayStartSwipe, SWIPE_HOLD_MS } from "@waypoint/web-core/swipe";

import { Icon } from "@/components/ui/Icon";
import { StatusLamp } from "@/components/ui/StatusLamp";
import { cx } from "@/lib/cx";
import { usePointerUI } from "@/lib/layout";

import { useMessageFork } from "../fork/MessageFork";
import { MessageMenu } from "../fork/MessageMenu";

import styles from "./Bubble.module.css";

// Letting go past this opens the menu.
const SWIPE_DISTANCE = 56;
// How far the message follows the finger.
const SWIPE_LIMIT = 68;
// A transcript is mostly scrolled, so a swipe must be clearly sideways.
const SWIPE_LEAN = 2;

function scrollsSideways(target: EventTarget, root: Element): boolean {
  for (let node = target instanceof Element ? target : null; node && node !== root; node = node.parentElement) {
    if (node.scrollWidth > node.clientWidth && /auto|scroll/.test(getComputedStyle(node).overflowX)) return true;
  }
  return false;
}

function maySwipe(event: PointerEvent<Element>): boolean {
  return mayStartSwipe({
    pointerType: event.pointerType,
    x: event.clientX,
    width: window.innerWidth,
    selecting: window.getSelection()?.isCollapsed === false,
    scrollsSideways: scrollsSideways(event.target, event.currentTarget),
  });
}

interface MessageMenuOptions {
  // The message's event, where it can have a menu.
  sequence?: number;
  own: boolean;
  text?: string;
  pending?: boolean;
}

// The parts a message a fork can be cut at gets: a button that shows on hover or keyboard focus,
// the menu it opens, and on touch a swipe to the left that opens it too.
export function useMessageMenu({ sequence, own, text = "", pending }: MessageMenuOptions) {
  const fork = useMessageFork();
  const pointer = usePointerUI();
  const [menu, setMenu] = useState(false);
  const [asked, setAsked] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const forks = !pending && sequence !== undefined && fork !== null && fork.forkable.has(sequence);
  // This message's fork is on its way: its button says so, on touch too.
  const busy = forks && fork.pending === sequence;
  const openMenu = () => {
    setAsked(true);
    setMenu((open) => !open);
  };
  const swipe = useSwipeAction({
    disabled: !forks || pointer,
    onAction: openMenu,
    threshold: SWIPE_DISTANCE,
    limit: SWIPE_LIMIT,
    lean: SWIPE_LEAN,
    holdMs: SWIPE_HOLD_MS,
    mayStart: maySwipe,
  });
  const swipes = forks && !pointer;

  return {
    forks,
    busy,
    // For what the swipe moves: the bubble, or the pictures with it.
    moving: swipes
      ? {
          ...swipe.handlers,
          onClickCapture: (event: MouseEvent) => {
            if (!swipe.consumeClick()) return;
            event.preventDefault();
            event.stopPropagation();
          },
          style: swipe.offset ? ({ transform: `translateX(${swipe.offset}px)` } as CSSProperties) : undefined,
        }
      : {},
    moves: swipes && cx(styles.swipes, swipe.swiping && styles.swiping),
    reveal:
      swipe.offset < 0 ? (
        // It keeps its place as the message slides off it.
        <span className={styles.reveal} style={{ translate: `${-swipe.offset}px`, opacity: Math.max(0, -swipe.offset - 16) / 40 }} aria-hidden="true">
          <Icon name="branch" size={18} />
        </span>
      ) : null,
    button: forks ? (
      <button
        ref={trigger}
        type="button"
        className={cx(styles.fork, busy && styles.forking)}
        aria-label={busy ? "Forking" : "Fork"}
        aria-busy={busy || undefined}
        aria-haspopup="dialog"
        aria-expanded={menu}
        onClick={openMenu}
      >
        {busy ? <StatusLamp state="working" size="sm" /> : <Icon name="branch" size={13} strokeWidth={1.9} />}
      </button>
    ) : null,
    menu: asked && forks ? <MessageMenu fork={fork} sequence={sequence} text={text} own={own} open={menu} onClose={() => setMenu(false)} triggerRef={trigger} /> : null,
  };
}
