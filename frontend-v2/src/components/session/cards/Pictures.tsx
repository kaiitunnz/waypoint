"use client";

import { useRef, useState, type CSSProperties, type ReactNode } from "react";

import { attachmentThumbnailUrl, attachmentUrl, type ThumbnailSize } from "@waypoint/web-core/api";
import { isPlainPrimaryClick } from "@waypoint/web-core/keyboard";
import { attachmentPictures, pictureSize, tileFit, type Size } from "@waypoint/web-core/pictures";
import { pictureBox, pictureGrid, pictureRoom, thumbnailSize, type PicturePlace } from "@waypoint/web-core/session/pictureLayout";
import type { AttachmentSpec } from "@waypoint/web-core/types";

import { Icon } from "@/components/ui/Icon";
import { pictureTriggerProps, useOpenPictures } from "@/components/viewer/PictureViewerProvider";
import { cx } from "@/lib/cx";
import { usePhoneLayout } from "@/lib/layout";

import { useSessionContext } from "../SessionContext";
import styles from "./Pictures.module.css";

const screenDensity = () => (typeof window === "undefined" ? 1 : window.devicePixelRatio || 1);

interface PreviewProps {
  thumbnail: string;
  // The thumbnail asked for, on its longest side.
  size: ThumbnailSize;
  original: string;
  natural: Size | null;
  // Where the picture sits in its box, as shares of it; the whole box where absent.
  share?: Size;
  // The largest side of a square, which holds a picture smaller than it at its own size.
  side?: number;
  // The URL on screen, or null where there is none.
  onShown: (url: string | null) => void;
}

function placed(share: Size): CSSProperties {
  return {
    left: `${((1 - share.width) / 2) * 100}%`,
    top: `${((1 - share.height) / 2) * 100}%`,
    width: `${share.width * 100}%`,
    height: `${share.height * 100}%`,
  };
}

// A picture's image in its place: the thumbnail, else the original, else the missing mark.
function Preview({ thumbnail, size, original, natural, share, side, onShown }: PreviewProps) {
  const { socketOpens = 0 } = useSessionContext();
  const sources = [thumbnail, original];
  // How many sources have failed, and the socket's count when this round of tries began.
  const [round, setRound] = useState({ since: socketOpens, failed: 0 });
  const [loaded, setLoaded] = useState<{ url: string; size: Size } | null>(null);
  // Neither source gave it: the round starts over once the socket has opened again.
  if (round.failed >= sources.length && round.since !== socketOpens) setRound({ since: socketOpens, failed: 0 });
  const src: string | undefined = sources[round.failed];
  if (src === undefined) {
    return (
      <span className={styles.state} aria-hidden="true">
        <Icon name="image-off" size={22} strokeWidth={1.6} />
      </span>
    );
  }
  // A thumbnail at the size asked for says nothing of how large its picture is.
  const drawn = loaded?.url === src && (src === original || Math.max(loaded.size.width, loaded.size.height) < size) ? loaded.size : null;
  const fit = side === undefined ? null : tileFit(natural ?? drawn, side);
  return (
    <>
      {loaded?.url === src ? null : (
        <span className={styles.state} aria-hidden="true">
          <Icon name="image" size={22} strokeWidth={1.6} />
        </span>
      )}
      {/* A token-query URL: next/image cannot optimise it. */}
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img
        className={styles.image}
        src={src}
        alt=""
        loading="lazy"
        decoding="async"
        draggable={false}
        style={{ ...(share ? placed(share) : null), ...(fit ? { objectFit: fit.fit, objectPosition: fit.position } : null) }}
        onLoad={(event) => {
          setLoaded({ url: src, size: { width: event.currentTarget.naturalWidth, height: event.currentTarget.naturalHeight } });
          onShown(src);
        }}
        onError={() => {
          if (round.failed + 1 >= sources.length) onShown(null);
          setRound((current) => ({ ...current, failed: round.failed + 1 }));
        }}
      />
    </>
  );
}

interface PicturesProps {
  // The images of one message or call.
  specs: AttachmentSpec[];
  place: PicturePlace;
  // The text they were sent with.
  caption?: string;
  // Stands in for the files' names, as the file a call opened does for its pictures.
  name?: string | null;
}

// Pictures in the transcript: one in a box of its shape, several in a grid of squares. Each is a link
// to its original that opens the viewer at it.
export function Pictures({ specs, place, caption, name }: PicturesProps) {
  const { host, token, sessionId } = useSessionContext();
  const phone = usePhoneLayout();
  const open = useOpenPictures();
  // What each tile shows, for the viewer to draw while an original loads.
  const shown = useRef(new Map<string, string>());
  if (specs.length === 0) return null;
  const { share } = pictureRoom(place, phone);
  const widest = (px: number) => `min(${px}px, ${share * 100}%)`;

  const view = (index: number) => {
    const pictures = attachmentPictures(specs, host, token, sessionId).map((picture) => ({
      ...picture,
      name: name ?? picture.name,
      caption,
      previewUrl: shown.current.get(picture.key),
    }));
    open(pictures, index);
  };

  const tile = (spec: AttachmentSpec, index: number, className: string, style: CSSProperties, cover: Size, extra: ReactNode, more = 0, square?: number) => {
    const natural = pictureSize(spec);
    const size = thumbnailSize(cover, natural, screenDensity());
    const original = attachmentUrl(host, token, sessionId, spec.id);
    const label = name ?? spec.filename;
    return (
      <a
        key={spec.id}
        href={original}
        target="_blank"
        rel="noreferrer"
        className={cx(styles.picture, className, place === "tool" && styles.tool)}
        style={style}
        title={label}
        aria-label={more > 0 ? `${label}, and ${more} more` : label}
        aria-haspopup="dialog"
        {...pictureTriggerProps}
        onClick={(event) => {
          if (!isPlainPrimaryClick(event)) return;
          event.preventDefault();
          view(index);
        }}
      >
        <Preview
          thumbnail={attachmentThumbnailUrl(host, token, sessionId, spec.id, size)}
          size={size}
          original={original}
          natural={natural}
          share={square === undefined ? pictureBox(natural, place, phone).image : undefined}
          // A picture of unknown size may be smaller than its box, as in a square.
          side={square ?? (natural ? undefined : cover.width)}
          onShown={(url) => {
            if (url) shown.current.set(spec.id, url);
            else shown.current.delete(spec.id);
          }}
        />
        {extra}
      </a>
    );
  };

  if (specs.length === 1) {
    const box = pictureBox(pictureSize(specs[0]), place, phone);
    return tile(
      specs[0],
      0,
      styles.box,
      { width: widest(box.width), aspectRatio: `${box.width} / ${box.height}` },
      { width: box.width * box.image.width, height: box.height * box.image.height },
      box.cut ? (
        <span className={styles.cut} aria-hidden="true">
          <Icon name="expand" size={13} strokeWidth={2.2} />
        </span>
      ) : null,
    );
  }

  const grid = pictureGrid(specs.length, place, phone);
  return (
    <div className={styles.grid} style={{ width: widest(grid.width), gridTemplateColumns: `repeat(${grid.columns}, minmax(0, 1fr))` }}>
      {specs.slice(0, grid.shown).map((spec, index) => {
        const more = index === grid.shown - 1 ? grid.more : 0;
        return tile(
          spec,
          index,
          styles.square,
          grid.lastRow?.index === index ? { gridColumnStart: grid.lastRow.column } : {},
          { width: grid.side, height: grid.side },
          more > 0 ? (
            <span className={styles.more} aria-hidden="true">
              +{more}
            </span>
          ) : null,
          more,
          grid.side,
        );
      })}
    </div>
  );
}
