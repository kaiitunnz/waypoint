"use client";

import { useMemo, useRef, useState, type CSSProperties } from "react";

import { attachmentThumbnailUrl, attachmentUrl } from "@waypoint/web-core/api";
import { isPlainPrimaryClick } from "@waypoint/web-core/keyboard";
import { attachmentPictures, pictureSize, type Picture, type PictureSpec, type Size } from "@waypoint/web-core/pictures";
import { boxLimit, gridLimit, PICTURE_GAP, pictureBox, pictureGrid, pictureRoom, squareImageMax, thumbnailSize, type PictureBox, type PictureGrid, type PicturePlace, type WidthLimit } from "@waypoint/web-core/session/pictureLayout";
import { previewRound, type PreviewRound } from "@waypoint/web-core/session/picturePreview";
import type { AttachmentSpec } from "@waypoint/web-core/types";

import { Icon } from "@/components/ui/Icon";
import { pictureTriggerProps, useOpenPictures } from "@/components/viewer/PictureViewerProvider";
import { cx } from "@/lib/cx";
import { usePhoneLayout } from "@/lib/layout";

import { useSessionContext } from "../SessionContext";
import styles from "./Pictures.module.css";

// A picture stands in a box of its own shape, or in a square of a grid, where the last square stands for
// `more` further pictures.
type Frame = { box: PictureBox } | { side: number; more: number };

// A width limit as a CSS length.
export function limitedWidth({ px, windows, plus }: WidthLimit): string {
  return `min(${px}px, calc(var(--window-height) * ${windows} + ${plus}px))`;
}

// The mark of a picture still loading, or one that will not.
function Mark({ name }: { name: "image" | "image-off" }) {
  return (
    <span className={styles.state} aria-hidden="true">
      <Icon name={name} size={22} strokeWidth={1.6} />
    </span>
  );
}

function placed(image: Size): CSSProperties {
  return {
    left: `${((1 - image.width) / 2) * 100}%`,
    top: `${((1 - image.height) / 2) * 100}%`,
    width: `${image.width * 100}%`,
    height: `${image.height * 100}%`,
  };
}

// In the middle of a square and no larger than `max`, from its start where the square is smaller.
function centred(max: Size): CSSProperties {
  return {
    left: `max(0px, 50% - ${max.width / 2}px)`,
    top: `max(0px, 50% - ${max.height / 2}px)`,
    width: `min(100%, ${max.width}px)`,
    height: `min(100%, ${max.height}px)`,
  };
}

interface PictureLinkProps {
  spec: PictureSpec;
  // The session that stores the picture.
  sessionId: string;
  frame: Frame;
  className: string;
  style: CSSProperties;
  onView: () => void;
  // The URL on screen, or null where there is none.
  onShown: (url: string | null) => void;
}

// One picture, a link to its original that a plain click opens in the viewer. It shows the thumbnail,
// else the original, else the missing mark.
export function PictureLink({ spec, sessionId, frame, className, style, onView, onShown }: PictureLinkProps) {
  const { host, token, socketOpens = 0 } = useSessionContext();
  const [round, setRound] = useState<PreviewRound>({ since: socketOpens, failed: 0 });
  const [loaded, setLoaded] = useState<{ url: string; size: Size } | null>(null);
  const natural = pictureSize(spec);
  const cover =
    "box" in frame
      ? { width: frame.box.width * frame.box.image.width, height: frame.box.height * frame.box.image.height }
      : { width: frame.side, height: frame.side };
  const original = attachmentUrl(host, token, sessionId, spec.id);
  const sources = [attachmentThumbnailUrl(host, token, sessionId, spec.id, thumbnailSize(cover, natural, window.devicePixelRatio)), original];
  const current = previewRound(round, sources.length, socketOpens);
  if (current !== round) setRound(current);
  const src: string | undefined = sources[round.failed];
  const arrived = loaded !== null && loaded.url === src;
  const squareMax = "side" in frame ? squareImageMax(natural ?? (arrived ? loaded.size : null)) : null;
  // A lone picture of unknown size shows whole: a cut to its square could hide part of it.
  const whole = "box" in frame && natural === null;
  const more = "side" in frame ? frame.more : 0;
  return (
    <a
      href={original}
      target="_blank"
      rel="noreferrer"
      className={cx(styles.picture, className)}
      style={style}
      title={spec.filename}
      aria-label={more > 0 ? `${spec.filename}, and ${more} more` : spec.filename}
      aria-haspopup="dialog"
      {...pictureTriggerProps}
      onClick={(event) => {
        if (!isPlainPrimaryClick(event)) return;
        event.preventDefault();
        onView();
      }}
    >
      {src === undefined ? (
        <Mark name="image-off" />
      ) : (
        <>
          {arrived ? null : <Mark name="image" />}
          {/* A token-query URL: next/image cannot optimise it. */}
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img
            className={cx(styles.image, whole && styles.whole)}
            src={src}
            alt=""
            loading="lazy"
            decoding="async"
            draggable={false}
            style={"box" in frame ? placed(frame.box.image) : squareMax ? centred(squareMax) : undefined}
            onLoad={(event) => {
              setLoaded({ url: src, size: { width: event.currentTarget.naturalWidth, height: event.currentTarget.naturalHeight } });
              onShown(src);
            }}
            onError={() => {
              if (round.failed + 1 >= sources.length) onShown(null);
              setRound((last) => ({ ...last, failed: round.failed + 1 }));
            }}
          />
        </>
      )}
      {"box" in frame && frame.box.cut ? (
        <span className={styles.cut} aria-hidden="true">
          <Icon name="expand" size={13} strokeWidth={2.2} />
        </span>
      ) : null}
      {more > 0 ? (
        <span className={styles.more} aria-hidden="true">
          +{more}
        </span>
      ) : null}
    </a>
  );
}

// A lone picture's frame: its box, no wider than its place allows.
export function loneFrame(spec: PictureSpec, place: PicturePlace, phone: boolean) {
  const box = pictureBox(pictureSize(spec), place, phone);
  const { share } = pictureRoom(place, phone);
  return {
    frame: { box },
    className: cx(styles.box, place === "tool" && styles.tool),
    style: { width: `min(${limitedWidth(boxLimit(box))}, ${share * 100}%)`, aspectRatio: `${box.width} / ${box.height}` },
  };
}

// The frame of one square of a grid; `more` counts the further pictures the last square stands for.
export function squareFrame(grid: PictureGrid, place: PicturePlace, more = 0, style: CSSProperties = {}) {
  return { frame: { side: grid.side, more }, className: cx(styles.square, place === "tool" && styles.tool), style };
}

// What each picture shows, kept for the viewer to draw while an original loads.
export function useShownPictures() {
  const shown = useRef(new Map<string, string>());
  return useMemo(
    () => ({
      show: (key: string, url: string | null) => {
        if (url) shown.current.set(key, url);
        else shown.current.delete(key);
      },
      withPreviews: (pictures: Picture[]) => pictures.map((picture) => ({ ...picture, previewUrl: shown.current.get(picture.key) })),
    }),
    [],
  );
}

// The largest side of one square of a grid, as a CSS length.
export function squareSide(grid: PictureGrid): string {
  return limitedWidth({ px: grid.side, windows: gridLimit(grid).windows / grid.columns, plus: 0 });
}

interface PicturesProps {
  // The images of one message or call.
  specs: AttachmentSpec[];
  place: PicturePlace;
  // The text they were sent with.
  caption?: string;
}

// Pictures in the transcript: one in a box of its shape, several in a grid of squares.
export function Pictures({ specs, place, caption }: PicturesProps) {
  const { host, token, sessionId } = useSessionContext();
  const phone = usePhoneLayout();
  const open = useOpenPictures();
  const { show, withPreviews } = useShownPictures();
  if (specs.length === 0) return null;
  const { share } = pictureRoom(place, phone);
  const widest = (limit: WidthLimit) => `min(${limitedWidth(limit)}, ${share * 100}%)`;

  const view = (index: number) => {
    const pictures = withPreviews(attachmentPictures(specs, host, token, sessionId)).map((picture) => ({ ...picture, caption }));
    open(pictures, index);
  };

  if (specs.length === 1) {
    const [spec] = specs;
    return (
      <PictureLink
        key={spec.id}
        spec={spec}
        sessionId={sessionId}
        {...loneFrame(spec, place, phone)}
        onView={() => view(0)}
        onShown={(url) => show(spec.id, url)}
      />
    );
  }

  const grid = pictureGrid(specs.length, place, phone);
  return (
    <div
      className={styles.grid}
      style={{ width: widest(gridLimit(grid)), gridTemplateColumns: `repeat(${grid.columns}, minmax(0, 1fr))`, gap: PICTURE_GAP }}
    >
      {specs.slice(0, grid.shown).map((spec, index) => (
        <PictureLink
          key={spec.id}
          spec={spec}
          sessionId={sessionId}
          {...squareFrame(
            grid,
            place,
            index === grid.shown - 1 ? grid.more : 0,
            grid.lastRow?.index === index ? { gridColumnStart: grid.lastRow.column } : {},
          )}
          onView={() => view(index)}
          onShown={(url) => show(spec.id, url)}
        />
      ))}
    </div>
  );
}
