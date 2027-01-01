"use client";

import { useEffect, useImperativeHandle, useLayoutEffect, useState, type Ref } from "react";

import { fetchFile } from "@waypoint/web-core/download";
import { fitPicture, pictureSize, sizeForFit, type Picture, type Size } from "@waypoint/web-core/pictures";

import { Icon } from "@/components/ui/Icon";
import { cx } from "@/lib/cx";

import { useZoom } from "./useZoom";
import styles from "./PictureViewer.module.css";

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

// What the viewer's keys do to the slide on screen.
export interface SlideHandle {
  zoomByKey: (direction: 1 | -1 | 0) => void;
}

interface PictureSlideProps {
  ref?: Ref<SlideHandle>;
  picture: Picture;
  // The slide on screen: the only one that zooms.
  active: boolean;
  // Whether the picture's bytes are read ahead of a share.
  read: boolean;
  onZoomed: (zoomed: boolean) => void;
  onBytes: (key: string, file: File | null) => void;
}

export function PictureSlide({ ref, picture, active, read, onZoomed, onBytes }: PictureSlideProps) {
  const [stage, setStage] = useState<(Size & { beside: number }) | null>(null);
  const [preview, setPreview] = useState<Size | null>(null);
  const [full, setFull] = useState<Size | null>(null);
  const [previewFailed, setPreviewFailed] = useState(false);
  const [failed, setFailed] = useState(false);
  const src = useSource(picture, read, onBytes);
  const previewSrc = picture.previewUrl ?? picture.thumbnailUrl;

  const natural = sizeForFit(pictureSize(picture), full, preview);
  // A picture that will not load has no box, so nothing on it zooms.
  const box = !failed && natural && stage ? fitPicture(natural, stage, stage.beside) : null;
  const { scroller, zoom, zoomByKey, handlers } = useZoom({ natural, box, stage, active, onZoomed });
  useImperativeHandle(ref, () => ({ zoomByKey }), [zoomByKey]);

  useLayoutEffect(() => {
    const element = scroller.current;
    if (!element) return;
    // The stage is the outer box, which scrollbars leave alone, so those a zoom brings do not refit it.
    const measure = () => setStage({ width: element.offsetWidth, height: element.offsetHeight, beside: element.clientWidth });
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [scroller]);

  const zoomed = zoom > 1;
  const sized = box ? { width: box.width * zoom, height: box.height * zoom } : undefined;
  return (
    <div
      ref={scroller}
      className={cx(styles.scroller, box?.tall && styles.tall, zoomed && styles.zoomed)}
      data-scroller=""
      // A tab stop while it scrolls, so it can be paged. It stays focusable once it stops, or a focus
      // on it would go to the body.
      tabIndex={zoomed || box?.tall ? 0 : -1}
      {...handlers}
    >
      {failed ? (
        <div className={styles.missing}>
          <span className={styles.missingNote} data-keep="">
            <Icon name="file" size={28} />
            <span>Picture unavailable</span>
          </span>
        </div>
      ) : (
        <div className={styles.canvas}>
          {/* Until something is drawn in it, its room is beside the picture. */}
          <div className={cx(styles.box, !box && styles.unsized)} style={sized} data-keep={preview || full ? "" : undefined}>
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
