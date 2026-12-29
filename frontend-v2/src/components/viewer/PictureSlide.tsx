"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState, type MouseEvent as ReactMouseEvent, type PointerEvent } from "react";
import { flushSync } from "react-dom";

import { fetchFile } from "@waypoint/web-core/download";
import {
  clampZoom,
  fitPicture,
  isDoubleTap,
  maxZoom,
  pictureSize,
  sizeForFit,
  tapZoom,
  zoomScroll,
  type Picture,
  type Point,
  type Size,
  type Tap,
} from "@waypoint/web-core/pictures";

import { Icon } from "@/components/ui/Icon";
import { cx } from "@/lib/cx";

import styles from "./PictureViewer.module.css";

// Pixels a finger or pointer may wander and still be a press.
const PRESS_SLOP = 10;
// An image with no size of its own, as some SVG files have none.
const sizeOf = (image: HTMLImageElement): Size => ({ width: image.naturalWidth || 300, height: image.naturalHeight || 150 });

// The original to show. On a client that shares files, its bytes are read first: a share must have
// them inside the tap.
function useSource(picture: Picture, read: boolean, onBytes: (key: string, file: File | null) => void): string | null {
  const [source, setSource] = useState<string | null>(null);
  useEffect(() => {
    if (!read) return;
    let made: string | null = null;
    let gone = false;
    const reading = new AbortController();
    fetchFile(picture.url, picture.name, reading.signal).then(
      (file) => {
        if (gone) return;
        made = URL.createObjectURL(file);
        setSource(made);
        onBytes(picture.key, file);
      },
      // The plain image reports its own failure.
      () => {
        if (!gone) setSource(picture.url);
      },
    );
    return () => {
      gone = true;
      reading.abort();
      if (made) URL.revokeObjectURL(made);
      onBytes(picture.key, null);
    };
  }, [read, picture.url, picture.name, picture.key, onBytes]);
  return read ? source : picture.url;
}

interface PictureSlideProps {
  picture: Picture;
  // The slide on screen: the only one that zooms.
  active: boolean;
  // Whether the picture's bytes are read ahead of a share.
  read: boolean;
  onZoomed: (zoomed: boolean) => void;
  onBytes: (key: string, file: File | null) => void;
}

export function PictureSlide({ picture, active, read, onZoomed, onBytes }: PictureSlideProps) {
  const scroller = useRef<HTMLDivElement>(null);
  const [stage, setStage] = useState<(Size & { beside: number }) | null>(null);
  const [preview, setPreview] = useState<Size | null>(null);
  const [full, setFull] = useState<Size | null>(null);
  const [previewFailed, setPreviewFailed] = useState(false);
  const [failed, setFailed] = useState(false);
  const [zoom, setZoom] = useState(1);
  const zoomRef = useRef(1);
  const src = useSource(picture, read, onBytes);
  const previewSrc = picture.previewUrl ?? picture.thumbnailUrl;

  const natural = sizeForFit(pictureSize(picture), full, preview);
  const box = natural && stage ? fitPicture(natural, stage, stage.beside) : null;
  const latest = useRef({ natural, box });
  useLayoutEffect(() => {
    latest.current = { natural, box };
  });

  useLayoutEffect(() => {
    const element = scroller.current;
    if (!element) return;
    // The stage is the outer box, which scrollbars leave alone, so those a zoom brings do not refit it.
    const measure = () => setStage({ width: element.offsetWidth, height: element.offsetHeight, beside: element.clientWidth });
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const rest = useCallback(() => {
    zoomRef.current = 1;
    setZoom(1);
    scroller.current?.scrollTo(0, 0);
  }, []);
  // A turned screen or a slide left behind starts again from the fit.
  useEffect(() => {
    if (zoomRef.current !== 1) {
      rest();
      onZoomed(false);
    }
  }, [active, stage?.width, stage?.height, rest, onZoomed]);

  const zoomTo = useCallback(
    (next: number, focal: Point) => {
      const element = scroller.current;
      const { natural: size, box: fit } = latest.current;
      if (!element || !size || !fit) return;
      const to = clampZoom(next, maxZoom(size, fit));
      const from = zoomRef.current;
      if (to === from) return;
      // Where the picture is seen: the room beside any scrollbars.
      const room = { width: element.clientWidth, height: element.clientHeight };
      const scroll = zoomScroll({ fit, stage: room, from, to, scroll: { x: element.scrollLeft, y: element.scrollTop }, focal });
      zoomRef.current = to;
      // The box is drawn at its new size before the scroll is set within it.
      flushSync(() => setZoom(to));
      element.scrollLeft = scroll.x;
      element.scrollTop = scroll.y;
      onZoomed(to > 1);
    },
    [onZoomed],
  );
  const within = useCallback((x: number, y: number): Point => {
    const rect = scroller.current?.getBoundingClientRect();
    return { x: x - (rect?.left ?? 0), y: y - (rect?.top ?? 0) };
  }, []);
  const toggle = useCallback(
    (x: number, y: number) => {
      const { natural: size, box: fit } = latest.current;
      if (!size || !fit) return;
      zoomTo(zoomRef.current > 1 ? 1 : tapZoom(size, fit), within(x, y));
    },
    [zoomTo, within],
  );

  // Pinch and double tap. The browser pans natively (see `touch-action`); zooming is ours.
  useEffect(() => {
    const element = scroller.current;
    if (!element || !active) return;
    const spread = (event: TouchEvent) => {
      const [a, b] = [event.touches[0], event.touches[1]];
      return { distance: Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY), x: (a.clientX + b.clientX) / 2, y: (a.clientY + b.clientY) / 2 };
    };
    let pinch: { distance: number; zoom: number } | null = null;
    let press: Point | null = null;
    let last: Tap | null = null;
    const start = (event: TouchEvent) => {
      if (event.touches.length === 2) {
        pinch = { distance: spread(event).distance, zoom: zoomRef.current };
        press = null;
        return;
      }
      press = event.touches.length === 1 ? { x: event.touches[0].clientX, y: event.touches[0].clientY } : null;
    };
    const move = (event: TouchEvent) => {
      if (pinch && event.touches.length === 2) {
        if (event.cancelable) event.preventDefault();
        const now = spread(event);
        zoomTo((pinch.zoom * now.distance) / Math.max(1, pinch.distance), within(now.x, now.y));
        return;
      }
      if (press && Math.hypot(event.touches[0].clientX - press.x, event.touches[0].clientY - press.y) > PRESS_SLOP) press = null;
    };
    const end = (event: TouchEvent) => {
      if (event.touches.length < 2) pinch = null;
      if (!press || event.touches.length > 0) return;
      press = null;
      const touch = event.changedTouches[0];
      const tap = { x: touch.clientX, y: touch.clientY, at: event.timeStamp };
      if (isDoubleTap(last, tap)) {
        last = null;
        toggle(tap.x, tap.y);
      } else {
        last = tap;
      }
    };
    const cancel = () => {
      pinch = null;
      press = null;
    };
    element.addEventListener("touchstart", start, { passive: true });
    element.addEventListener("touchmove", move, { passive: false });
    element.addEventListener("touchend", end);
    element.addEventListener("touchcancel", cancel);
    return () => {
      element.removeEventListener("touchstart", start);
      element.removeEventListener("touchmove", move);
      element.removeEventListener("touchend", end);
      element.removeEventListener("touchcancel", cancel);
    };
  }, [active, zoomTo, toggle, within]);

  // A mouse clicks to zoom and drags a zoomed picture; a finger's click is ignored.
  const mouse = useRef<{ touch: boolean; from: { x: number; y: number; left: number; top: number } | null; dragged: boolean }>({ touch: false, from: null, dragged: false });
  const onPointerDown = (event: PointerEvent<HTMLDivElement>) => {
    const state = mouse.current;
    state.touch = event.pointerType === "touch";
    state.dragged = false;
    state.from = null;
    // A press on the scroller itself is on its scrollbar, which scrolls by itself.
    if (state.touch || event.button !== 0 || zoomRef.current === 1 || event.target === event.currentTarget) return;
    const element = event.currentTarget;
    state.from = { x: event.clientX, y: event.clientY, left: element.scrollLeft, top: element.scrollTop };
  };
  const onPointerMove = (event: PointerEvent<HTMLDivElement>) => {
    const state = mouse.current;
    if (!state.from) return;
    // The button came up where the picture could not hear it.
    if (!(event.buttons & 1)) {
      state.from = null;
      return;
    }
    const dx = event.clientX - state.from.x;
    const dy = event.clientY - state.from.y;
    // Captured once it is a drag, not before: a capture takes the click from the picture.
    if (!state.dragged && Math.hypot(dx, dy) > PRESS_SLOP) {
      state.dragged = true;
      event.currentTarget.setPointerCapture(event.pointerId);
    }
    event.currentTarget.scrollLeft = state.from.left - dx;
    event.currentTarget.scrollTop = state.from.top - dy;
  };
  const release = () => {
    mouse.current.from = null;
  };
  const onClick = (event: ReactMouseEvent<HTMLDivElement>) => {
    const state = mouse.current;
    if (state.touch || state.dragged || !(event.target instanceof HTMLImageElement)) return;
    toggle(event.clientX, event.clientY);
  };

  const zoomed = zoom > 1;
  const sized = box ? { width: box.width * zoom, height: box.height * zoom } : undefined;
  return (
    <div
      ref={scroller}
      className={cx(styles.scroller, box?.tall && styles.tall, zoomed && styles.zoomed)}
      data-scroller=""
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={release}
      onPointerCancel={release}
      onClick={onClick}
    >
      {failed ? (
        <div className={styles.missing}>
          <Icon name="file" size={28} />
          <span>Picture unavailable</span>
        </div>
      ) : (
        <div className={styles.canvas}>
          <div className={cx(styles.box, !box && styles.unsized)} style={sized}>
            {previewSrc && !previewFailed && !full ? (
              // A blob or token-query URL: next/image cannot optimise it.
              // eslint-disable-next-line @next/next/no-img-element
              <img
                className={styles.preview}
                src={previewSrc}
                alt=""
                draggable={false}
                onLoad={(event) => setPreview(sizeOf(event.currentTarget))}
                onError={() => setPreviewFailed(true)}
              />
            ) : null}
            {src ? (
              // eslint-disable-next-line @next/next/no-img-element
              <img
                className={cx(styles.full, full && styles.ready)}
                src={src}
                alt={picture.name}
                draggable={false}
                onLoad={(event) => setFull(sizeOf(event.currentTarget))}
                onError={() => setFailed(true)}
              />
            ) : null}
          </div>
        </div>
      )}
      {!failed && !full && !(box && preview) ? <span className={styles.spinner} aria-hidden="true" /> : null}
    </div>
  );
}
