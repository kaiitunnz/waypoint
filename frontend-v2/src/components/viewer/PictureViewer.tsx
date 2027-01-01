"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type MouseEvent, type PointerEvent } from "react";
import { createPortal } from "react-dom";

import { canShareFiles, saveFile } from "@waypoint/web-core/download";
import { clampIndex, DOUBLE_TAP_MS, hasWandered, loadedIndexes, pressCloses, type Picture, type PressPoint } from "@waypoint/web-core/pictures";

import { FileName } from "@/components/ui/FileName";
import { Icon } from "@/components/ui/Icon";
import { IconButton } from "@/components/ui/IconButton";
import { Cut } from "@/components/ui/Reveal";
import { useToast } from "@/components/ui/Toast";
import { useDialog } from "@/components/ui/useDialog";
import { VisuallyHidden } from "@/components/ui/VisuallyHidden";
import { cx } from "@/lib/cx";
import { usePointerUI } from "@/lib/layout";

import { PictureSlide, type SlideHandle } from "./PictureSlide";
import { TileImage } from "./TileImage";
import { useSwipeDismiss } from "./useSwipeDismiss";
import styles from "./PictureViewer.module.css";

export interface PictureViewerProps {
  pictures: Picture[];
  start: number;
  onClose: () => void;
}

// How long a scroll must rest before the picture under it counts as shown.
const SETTLE_MS = 100;
// What an arrow key scrolls a tall or zoomed picture by.
const SCROLL_STEP = 80;
const ARROWS = new Map([
  ["ArrowLeft", [-1, 0]],
  ["ArrowRight", [1, 0]],
  ["ArrowUp", [0, -1]],
  ["ArrowDown", [0, 1]],
]);
const ZOOM_KEYS = new Map<string, 1 | -1 | 0>([
  ["+", 1],
  ["=", 1],
  ["-", -1],
  ["0", 0],
]);
// What scrolls a long caption that has the focus.
const CAPTION_KEYS = new Set(["ArrowUp", "ArrowDown", "Home", "End"]);
// The drag over which the backdrop would fade from opaque to clear; it stops at 30% opaque.
const FADE_DISTANCE = 500;

const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

// Where a press is: beside, unless on a control, the picture or text (`data-keep`), or a scrollbar.
// Read from the point, as a captured pointer, which every finger is, reports where it went down.
function pressPoint({ clientX: x, clientY: y, currentTarget }: PointerEvent<HTMLElement>, track: Element | null): PressPoint {
  const at = document.elementFromPoint(x, y);
  // The track is hit only through a slide that is not the current one yet, which is inert.
  let beside = at !== null && currentTarget.contains(at) && at !== track && !at.closest("button, a, [data-keep]");
  if (beside && at?.hasAttribute("data-scroller")) {
    const box = at.getBoundingClientRect();
    beside = x - box.left < at.clientWidth && y - box.top < at.clientHeight;
  }
  return { x, y, beside };
}

// Takes the second tap of a double tap, which would land on what the viewer stood on.
function coverBriefly() {
  const cover = document.createElement("div");
  cover.className = styles.cover;
  // Its press would take the focus from where closing puts it.
  cover.onmousedown = (event) => event.preventDefault();
  document.body.appendChild(cover);
  window.setTimeout(() => cover.remove(), DOUBLE_TAP_MS);
}

export function PictureViewer({ pictures, start, onClose }: PictureViewerProps) {
  const pointer = usePointerUI();
  const { toast } = useToast();
  const panel = useRef<HTMLDivElement>(null);
  const stage = useRef<HTMLDivElement>(null);
  const track = useRef<HTMLDivElement>(null);
  const strip = useRef<HTMLDivElement>(null);
  const caption = useRef<HTMLParagraphElement>(null);
  const shownSlide = useRef<SlideHandle>(null);
  const count = pictures.length;
  const [index, setIndex] = useState(() => clampIndex(start, count));
  // The picture a move goes to, ahead of the scroll that shows it.
  const target = useRef(index);
  // A move of ours is still on its way: a scroll that rests elsewhere was cut short, not chosen.
  const moving = useRef(false);
  const [zoomed, setZoomed] = useState(false);
  const bytes = useRef(new Map<string, File>());
  // The pictures whose download is under way.
  const saving = useRef(new Set<string>());
  const current = pictures[index];
  useDialog(true, onClose, panel);

  // A click or tap beside everything closes. It is decided on the click, the press's last event, so
  // none of the press lands under the viewer.
  const openedAt = useRef(0);
  useLayoutEffect(() => {
    openedAt.current = performance.now();
  }, []);
  const down = useRef<PressPoint | null>(null);
  const up = useRef<PressPoint | null>(null);
  const presses = {
    onPointerDown: (event: PointerEvent<HTMLDivElement>) => {
      up.current = null;
      // A second finger makes it a pinch, and a press at once is the double tap that opened the viewer.
      const press = event.isPrimary && event.button === 0 && event.timeStamp - openedAt.current > DOUBLE_TAP_MS;
      down.current = press ? pressPoint(event, track.current) : null;
    },
    onPointerMove: (event: PointerEvent<HTMLDivElement>) => {
      if (down.current && hasWandered(down.current, { x: event.clientX, y: event.clientY })) down.current = null;
    },
    onPointerUp: (event: PointerEvent<HTMLDivElement>) => {
      if (event.isPrimary) up.current = pressPoint(event, track.current);
    },
    onPointerCancel: () => {
      down.current = null;
    },
    onClick: (event: MouseEvent<HTMLDivElement>) => {
      // Only a first click: `detail` is 0 from a keyboard and 2 for a double click's second, whose
      // first may have moved what it was on. A touch screen can also give a near miss to a control.
      const first = event.detail === 1 && !(event.target as Element).closest("button, a");
      const close = first && pressCloses(down.current, up.current);
      down.current = null;
      if (!close) return;
      coverBriefly();
      onClose();
    },
  };

  const slide = () => track.current?.querySelector<HTMLElement>("[data-current] [data-scroller]") ?? null;
  const show = (at: number) => {
    // The slide left behind turns inert, which would drop a focus it holds to the body.
    if (slide()?.contains(document.activeElement)) panel.current?.focus({ preventScroll: true });
    target.current = at;
    setIndex(at);
    setZoomed(false);
  };
  const go = (at: number, smooth: boolean) => {
    const element = track.current;
    if (!element || at === target.current) return;
    moving.current = true;
    show(at);
    element.scrollTo({ left: at * element.clientWidth, behavior: smooth && !reducedMotion() ? "smooth" : "auto" });
  };
  const step = (delta: number) => go(clampIndex(target.current + delta, count), true);

  useLayoutEffect(() => {
    const element = track.current;
    if (!element) return;
    const align = () => {
      element.scrollLeft = target.current * element.clientWidth;
    };
    align();
    const observer = new ResizeObserver(align);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const settling = useRef<number | null>(null);
  useEffect(
    () => () => {
      if (settling.current !== null) window.clearTimeout(settling.current);
    },
    [],
  );
  const onScroll = () => {
    if (settling.current !== null) window.clearTimeout(settling.current);
    settling.current = window.setTimeout(() => {
      const element = track.current;
      if (!element || element.clientWidth === 0) return;
      const at = clampIndex(Math.round(element.scrollLeft / element.clientWidth), count);
      if (at === target.current) moving.current = false;
      // Scroll snap can end a smooth scroll early when a slide mounts.
      else if (moving.current) element.scrollTo({ left: target.current * element.clientWidth });
      else show(at);
    }, SETTLE_MS);
  };
  // A finger, wheel or mouse on the track takes the move over.
  const takeOver = () => {
    moving.current = false;
  };

  useEffect(() => {
    const row = strip.current;
    const tile = row?.querySelector<HTMLElement>("[aria-current]");
    if (!row || !tile) return;
    row.scrollTo({ left: tile.offsetLeft - (row.clientWidth - tile.offsetWidth) / 2 });
  }, [index]);

  // Only a caption that overflows is a tab stop.
  const [longCaption, setLongCaption] = useState(false);
  useLayoutEffect(() => {
    const element = caption.current;
    if (!element) return;
    const measure = () => setLongCaption(element.scrollHeight > element.clientHeight);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [current.caption]);

  // iOS zooms the page by its own gesture events whatever `touch-action` says.
  useEffect(() => {
    const element = panel.current;
    if (!element) return;
    const stop = (event: Event) => event.preventDefault();
    element.addEventListener("gesturestart", stop);
    return () => element.removeEventListener("gesturestart", stop);
  }, []);

  const drag = useSwipeDismiss(stage, () => zoomed || (slide()?.scrollTop ?? 0) > 0, onClose);

  const onBytes = useCallback((key: string, file: File | null) => {
    if (file) bytes.current.set(key, file);
    else bytes.current.delete(key);
  }, []);

  // Offered for a picture that will not draw too: the browser may not decode a file it can save.
  const save = async () => {
    const { key } = current;
    if (saving.current.has(key)) return;
    saving.current.add(key);
    try {
      // Nothing is awaited before the share, which needs the tap.
      await saveFile({ url: current.url, name: current.name, file: current.file ?? bytes.current.get(key), share: !pointer });
    } catch {
      toast({ message: "Couldn't download the picture", tone: "error" });
    } finally {
      saving.current.delete(key);
    }
  };

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.target === caption.current && CAPTION_KEYS.has(event.key)) return;
    const arrow = ARROWS.get(event.key);
    const zoomKey = ZOOM_KEYS.get(event.key);
    if (zoomKey !== undefined) shownSlide.current?.zoomByKey(zoomKey);
    // All four arrows pan a zoomed picture; otherwise the sideways ones move between pictures.
    else if (arrow && (zoomed || arrow[0] === 0)) slide()?.scrollBy({ left: arrow[0] * SCROLL_STEP, top: arrow[1] * SCROLL_STEP });
    else if (arrow) step(arrow[0]);
    else if (event.key === "Home") go(0, false);
    else if (event.key === "End") go(count - 1, false);
    else return;
    event.preventDefault();
  };

  const loaded = loadedIndexes(index, count);
  const many = count > 1;
  const place = `${index + 1} of ${count}`;
  const tile = pointer ? 56 : 48;
  return createPortal(
    <div
      ref={panel}
      role="dialog"
      aria-modal="true"
      aria-label="Picture viewer"
      tabIndex={-1}
      className={styles.viewer}
      style={{ "--viewer-fade": `${Math.max(0.3, 1 - drag / FADE_DISTANCE)}` } as CSSProperties}
      onKeyDown={onKeyDown}
      {...presses}
    >
      <div className={styles.bar}>
        <div className={styles.title}>
          <span className={styles.nameBox} data-keep="">
            <Cut text={current.name} className={styles.name}>
              <FileName name={current.name} />
            </Cut>
          </span>
          {many ? (
            <span className={styles.place} aria-hidden="true" data-keep="">
              {place}
            </span>
          ) : null}
        </div>
        <div className={styles.actions} data-keep="">
          <IconButton label="Download" className={styles.control} onClick={() => void save()}>
            <Icon name="download" size={20} />
          </IconButton>
          <IconButton label="Close" className={styles.control} onClick={onClose}>
            <Icon name="close" size={20} />
          </IconButton>
        </div>
      </div>

      <div ref={stage} className={styles.stage} style={drag ? { transform: `translateY(${drag}px)` } : undefined}>
        <div
          ref={track}
          className={cx(styles.track, zoomed && styles.locked)}
          // Not a tab stop, which Chromium would make it: the arrows move it.
          tabIndex={-1}
          onScroll={onScroll}
          onPointerDown={takeOver}
          onTouchStart={takeOver}
          onWheel={takeOver}
        >
          {pictures.map((picture, at) => (
            <div key={picture.key} className={styles.slide} data-current={at === index || undefined} inert={at !== index}>
              {loaded.includes(at) ? (
                <PictureSlide
                  ref={at === index ? shownSlide : undefined}
                  picture={picture}
                  active={at === index}
                  read={!pointer && !picture.file && canShareFiles()}
                  onZoomed={setZoomed}
                  onBytes={onBytes}
                />
              ) : null}
            </div>
          ))}
        </div>
        {pointer && many ? (
          <>
            <button type="button" className={cx(styles.arrow, styles.previous)} aria-label="Previous picture" aria-disabled={index === 0 || undefined} onClick={() => step(-1)}>
              <Icon name="chevron-left" size={22} />
            </button>
            <button type="button" className={cx(styles.arrow, styles.next)} aria-label="Next picture" aria-disabled={index === count - 1 || undefined} onClick={() => step(1)}>
              <Icon name="chevron-right" size={22} />
            </button>
          </>
        ) : null}
      </div>

      {current.caption ? (
        <p ref={caption} className={styles.caption} tabIndex={longCaption ? 0 : undefined} data-scroller="">
          <span className={styles.captionText} data-keep="">
            {current.caption}
          </span>
        </p>
      ) : null}
      {many ? (
        <div ref={strip} className={styles.strip}>
          <div className={styles.stripRow} data-keep="">
            {pictures.map((picture, at) => (
              <button
                key={picture.key}
                type="button"
                className={cx(styles.tile, at === index && styles.shown)}
                aria-label={`${picture.name}, ${at + 1} of ${count}`}
                aria-current={at === index ? "true" : undefined}
                onClick={() => go(at, false)}
              >
                <TileImage
                  src={picture.thumbnailUrl ?? picture.url}
                  fallback={picture.url}
                  known={picture}
                  side={tile}
                  className={styles.tileImage}
                  missing={<Icon name="file" size={16} />}
                />
              </button>
            ))}
          </div>
        </div>
      ) : null}
      <div role="status" aria-live="polite">
        <VisuallyHidden>{many ? `${current.name}, ${place}` : current.name}</VisuallyHidden>
      </div>
    </div>,
    document.body,
  );
}
