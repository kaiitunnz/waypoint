"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent } from "react";
import { createPortal } from "react-dom";

import { canShareFiles, saveFile } from "@waypoint/web-core/download";
import { loadedIndexes, stepIndex, type Picture } from "@waypoint/web-core/pictures";

import { FileName } from "@/components/ui/FileName";
import { Icon } from "@/components/ui/Icon";
import { IconButton } from "@/components/ui/IconButton";
import { useToast } from "@/components/ui/Toast";
import { useDialog } from "@/components/ui/useDialog";
import { VisuallyHidden } from "@/components/ui/VisuallyHidden";
import { cx } from "@/lib/cx";
import { usePointerUI } from "@/lib/layout";

import { PictureSlide } from "./PictureSlide";
import { TileImage } from "./TileImage";
import { useSwipeDismiss } from "./useSwipeDismiss";
import styles from "./PictureViewer.module.css";

export interface PictureViewerProps {
  pictures: Picture[];
  // The picture it opens at.
  start: number;
  onClose: () => void;
}

// How long a scroll must rest before the picture under it counts as shown.
const SETTLE_MS = 100;
// What an arrow key scrolls a tall or zoomed picture by.
const SCROLL_STEP = 80;
// A drag this far fades the page behind all the way it goes.
const FADE_DISTANCE = 500;

const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

// The full-screen picture viewer: one list of pictures, one shown at a time.
export function PictureViewer({ pictures, start, onClose }: PictureViewerProps) {
  const pointer = usePointerUI();
  const { toast } = useToast();
  const panel = useRef<HTMLDivElement>(null);
  const stage = useRef<HTMLDivElement>(null);
  const track = useRef<HTMLDivElement>(null);
  const strip = useRef<HTMLDivElement>(null);
  const count = pictures.length;
  const [index, setIndex] = useState(() => stepIndex(0, count, start));
  // The picture a move goes to, ahead of the scroll that shows it.
  const target = useRef(index);
  // A move of ours is still on its way: a scroll that rests elsewhere was cut short, not chosen.
  const moving = useRef(false);
  const [zoomed, setZoomed] = useState(false);
  const [missing, setMissing] = useState<ReadonlySet<string>>(() => new Set());
  const bytes = useRef(new Map<string, File>());
  const saving = useRef(false);
  const [canShare] = useState(() => canShareFiles());
  const current = pictures[index];
  useDialog(true, onClose, panel);

  const slide = () => track.current?.querySelector<HTMLElement>("[data-current] [data-scroller]") ?? null;
  const show = (at: number) => {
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
  const step = (delta: number) => go(stepIndex(target.current, count, delta), true);

  // Placed before the first paint, and again when the screen turns.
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
      const at = stepIndex(0, count, Math.round(element.scrollLeft / element.clientWidth));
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

  // The current strip tile stays in view.
  useEffect(() => {
    const row = strip.current;
    const tile = row?.querySelector<HTMLElement>("[aria-current]");
    if (!row || !tile) return;
    row.scrollTo({ left: tile.offsetLeft - (row.clientWidth - tile.offsetWidth) / 2 });
  }, [index]);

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
  const onMissing = useCallback((key: string) => setMissing((keys) => new Set(keys).add(key)), []);

  const gone = missing.has(current.key);
  const save = async () => {
    if (saving.current || gone) return;
    saving.current = true;
    try {
      // Nothing is awaited before the share, which needs the tap.
      await saveFile({ url: current.url, name: current.name, file: current.file ?? bytes.current.get(current.key), share: !pointer });
    } catch {
      toast({ message: "Couldn't download the picture", tone: "error" });
    } finally {
      saving.current = false;
    }
  };

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key === "ArrowLeft") step(-1);
    else if (event.key === "ArrowRight") step(1);
    else if (event.key === "Home") go(0, false);
    else if (event.key === "End") go(count - 1, false);
    else if (event.key === "ArrowUp") slide()?.scrollBy({ top: -SCROLL_STEP });
    else if (event.key === "ArrowDown") slide()?.scrollBy({ top: SCROLL_STEP });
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
    >
      <div className={styles.bar}>
        <div className={styles.title}>
          <FileName name={current.name} className={styles.name} />
          {many ? (
            <span className={styles.place} aria-hidden="true">
              {place}
            </span>
          ) : null}
        </div>
        <IconButton label="Download" className={styles.control} aria-disabled={gone || undefined} onClick={() => void save()}>
          <Icon name="download" size={20} />
        </IconButton>
        <IconButton label="Close" className={styles.control} onClick={onClose}>
          <Icon name="close" size={20} />
        </IconButton>
      </div>

      <div ref={stage} className={styles.stage} style={drag ? { transform: `translateY(${drag}px)` } : undefined}>
        <div
          ref={track}
          className={cx(styles.track, zoomed && styles.locked)}
          onScroll={onScroll}
          onPointerDown={takeOver}
          onTouchStart={takeOver}
          onWheel={takeOver}
        >
          {pictures.map((picture, at) => (
            <div key={picture.key} className={styles.slide} data-current={at === index || undefined} inert={at !== index}>
              {loaded.includes(at) ? (
                <PictureSlide
                  picture={picture}
                  active={at === index}
                  read={!pointer && canShare && !picture.file && !picture.url.startsWith("blob:")}
                  onZoomed={setZoomed}
                  onBytes={onBytes}
                  onMissing={onMissing}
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

      {current.caption ? <p className={styles.caption}>{current.caption}</p> : null}
      {many ? (
        <div ref={strip} className={styles.strip}>
          <div className={styles.stripRow}>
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
