"use client";

import { useRef, useState, type CSSProperties, type MouseEvent, type PointerEvent, type ReactNode } from "react";

import { splitImages } from "@waypoint/web-core/attachments";
import { useSwipeAction } from "@waypoint/web-core/hooks/useSwipeAction";
import { mayStartSwipe, SWIPE_HOLD_MS } from "@waypoint/web-core/swipe";
import type { AttachmentSpec } from "@waypoint/web-core/types";

import { Icon } from "@/components/ui/Icon";
import { cx } from "@/lib/cx";
import { usePointerUI } from "@/lib/layout";

import { useMessageFork } from "../fork/MessageFork";
import { MessageMenu } from "../fork/MessageMenu";

import { Attachments } from "./Attachments";
import styles from "./Bubble.module.css";
import { CopyButton } from "./CopyButton";
import { EventTime } from "./EventTime";
import { Markdown } from "./Markdown";
import { Pictures } from "./Pictures";

interface BubbleProps {
  tone: "agent" | "user";
  // The first agent bubble of a turn has the sharp origin corner; a user bubble always does.
  first?: boolean;
  text?: string;
  ts: string;
  // What the copy button copies, when it differs from `text`.
  copy?: string;
  attachments?: AttachmentSpec[];
  pending?: boolean;
  // The message's event, where it can have a menu of its own.
  sequence?: number;
  children?: ReactNode;
}

// How far a swipe on a message goes before letting go opens its menu, how far the message
// follows, and how much further sideways than up or down it must go: a transcript is mostly
// scrolled.
const SWIPE_DISTANCE = 56;
const SWIPE_LIMIT = 68;
const SWIPE_LEAN = 2;

// Whether the finger landed in something that scrolls sideways itself, such as a wide table.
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

// A message. The time and copy button sit inside its bubble, on the last line when it
// fits; otherwise on a row of their own. Its pictures stand outside the bubble, above the
// human's and below an agent's; with nothing else to say, only the time goes with them. A
// message a fork can be cut at has a menu: an icon by the time on hover or keyboard focus,
// and on touch a swipe to the left.
export function Bubble({ tone, first, text, ts, copy, attachments = [], pending, sequence, children }: BubbleProps) {
  const fork = useMessageFork();
  const pointer = usePointerUI();
  const [menu, setMenu] = useState(false);
  const [asked, setAsked] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const forks = !pending && sequence !== undefined && fork !== null && fork.forkable.has(sequence);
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

  const { images, others } = splitImages(attachments);
  const spare = others.length > 0 || children !== undefined;
  const said = text?.trim() ? text : undefined;
  const bare = images.length > 0 && said === undefined && !spare;

  const swipes = forks && !pointer;
  // The swipe moves the whole message: its bubble, or the pictures with it.
  const moving = swipes
    ? {
        ...swipe.handlers,
        onClickCapture: (event: MouseEvent) => {
          if (!swipe.consumeClick()) return;
          event.preventDefault();
          event.stopPropagation();
        },
        style: swipe.offset ? ({ transform: `translateX(${swipe.offset}px)` } as CSSProperties) : undefined,
      }
    : {};
  const moves = swipes && cx(styles.swipes, swipe.swiping && styles.swiping);
  const reveal =
    swipe.offset < 0 ? (
      // It keeps its place as the message slides off it.
      <span className={styles.reveal} style={{ translate: `${-swipe.offset}px`, opacity: Math.max(0, -swipe.offset - 16) / 40 }} aria-hidden="true">
        <Icon name="branch" size={18} />
      </span>
    ) : null;
  const forkButton = forks ? (
    <button ref={trigger} type="button" className={styles.fork} aria-label="Fork" aria-haspopup="dialog" aria-expanded={menu} onClick={openMenu}>
      <Icon name="branch" size={13} strokeWidth={1.9} />
    </button>
  ) : null;
  const menuOf =
    asked && forks ? (
      <MessageMenu fork={fork} sequence={sequence} text={text ?? ""} own={tone === "user"} open={menu} onClose={() => setMenu(false)} triggerRef={trigger} />
    ) : null;

  const alone = images.length === 0;
  const bubble = (
    <div
      className={cx(styles.bub, tone === "user" && styles.user, first && styles.first, forks && styles.forks, pending && alone && styles.pending, alone && moves)}
      {...(alone ? moving : {})}
    >
      {text !== undefined ? <Markdown text={text} reserve={!spare} /> : null}
      {children}
      <Attachments specs={others} />
      {spare ? <div className={styles.row} /> : null}
      <span className={styles.meta}>
        {forkButton}
        <EventTime ts={ts} />
        {!pending && (copy !== undefined || text !== undefined) ? <CopyButton text={copy ?? text ?? ""} /> : null}
      </span>
      {alone ? reveal : null}
    </div>
  );
  if (alone) {
    return (
      <>
        {bubble}
        {menuOf}
      </>
    );
  }

  const time = bare ? (
    <span className={styles.lone}>
      {forkButton}
      <EventTime ts={ts} />
    </span>
  ) : null;
  if (tone === "user") {
    return (
      <>
        <div className={cx(styles.stack, styles.mine, pending && styles.pending, moves)} data-pictures {...moving}>
          <Pictures specs={images} place="user" caption={said} />
          {bare ? time : bubble}
          {reveal}
        </div>
        {menuOf}
      </>
    );
  }
  return (
    <>
      <div className={cx(styles.stack, moves)} data-pictures {...moving}>
        {bare ? null : bubble}
        <div className={styles.indent}>
          <Pictures specs={images} place="agent" caption={said} />
        </div>
        {time}
        {reveal}
      </div>
      {menuOf}
    </>
  );
}
