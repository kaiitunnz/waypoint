"use client";

import { useRef, useState, type CSSProperties, type ReactNode } from "react";

import { attachmentThumbnailUrl, attachmentUrl, type ThumbnailSize } from "@waypoint/web-core/api";
import { isPlainPrimaryClick } from "@waypoint/web-core/keyboard";
import { attachmentPictures, pictureSize, tileFit, type Size } from "@waypoint/web-core/pictures";
import { PICTURE_GAP, pictureBox, pictureGrid, pictureRoom, thumbnailSize, wholeThumbnailSize, type PicturePlace } from "@waypoint/web-core/session/pictureLayout";
import { ownSize, previewRound, type PreviewRound } from "@waypoint/web-core/session/picturePreview";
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
  image?: Size;
  // The largest side of a square, which holds a picture smaller than it at its own size.
  side?: number;
  // All of the picture in its box, in the middle and never enlarged.
  whole?: boolean;
  // The URL on screen, or null where there is none.
  onShown: (url: string | null) => void;
}

function placed(image: Size): CSSProperties {
  return {
    left: `${((1 - image.width) / 2) * 100}%`,
    top: `${((1 - image.height) / 2) * 100}%`,
    width: `${image.width * 100}%`,
    height: `${image.height * 100}%`,
  };
}

// A picture's image in its place: the thumbnail, else the original, else the missing mark.
function Preview({ thumbnail, size, original, natural, image, side, whole, onShown }: PreviewProps) {
  const { socketOpens = 0 } = useSessionContext();
  const sources = [thumbnail, original];
  const [round, setRound] = useState<PreviewRound>({ since: socketOpens, failed: 0 });
  const [loaded, setLoaded] = useState<{ url: string; size: Size } | null>(null);
  const current = previewRound(round, sources.length, socketOpens);
  if (current !== round) setRound(current);
  const src: string | undefined = sources[round.failed];
  if (src === undefined) {
    return (
      <span className={styles.state} aria-hidden="true">
        <Icon name="image-off" size={22} strokeWidth={1.6} />
      </span>
    );
  }
  const drawn = loaded?.url === src ? ownSize(loaded.size, src === original ? null : size) : null;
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
        className={cx(styles.image, whole && styles.whole)}
        src={src}
        alt=""
        loading="lazy"
        decoding="async"
        draggable={false}
        style={{ ...(image ? placed(image) : null), ...(fit ? { objectFit: fit.fit, objectPosition: fit.position } : null) }}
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
  );
}

interface PictureLinkProps {
  spec: AttachmentSpec;
  // Its place among the message's pictures.
  index: number;
  name: string;
  // A box of the picture's shape, or a square of a grid.
  className: string;
  style: CSSProperties;
  // What the picture covers on screen, in CSS px.
  cover: Size;
  // Where the picture sits in its box; absent in a square.
  image?: Size;
  // The side of the square it stands in, in a grid.
  square?: number;
  // How many more pictures this one stands for.
  more?: number;
  onView: (index: number) => void;
  // The URL on screen for the picture of this id, or null where there is none.
  onShown: (id: string, url: string | null) => void;
  children?: ReactNode;
}

// One picture in its place, a link to its original that a plain click opens in the viewer.
function PictureLink({ spec, index, name, className, style, cover, image, square, more = 0, onView, onShown, children }: PictureLinkProps) {
  const { host, token, sessionId } = useSessionContext();
  const natural = pictureSize(spec);
  // With no size to shape its box, a picture alone would lose what a cut to the square left out.
  const whole = natural === null && square === undefined;
  const size = whole ? wholeThumbnailSize(cover.width, screenDensity()) : thumbnailSize(cover, natural, screenDensity());
  const original = attachmentUrl(host, token, sessionId, spec.id);
  return (
    <a
      href={original}
      target="_blank"
      rel="noreferrer"
      className={cx(styles.picture, className)}
      style={style}
      title={name}
      aria-label={more > 0 ? `${name}, and ${more} more` : name}
      aria-haspopup="dialog"
      {...pictureTriggerProps}
      onClick={(event) => {
        if (!isPlainPrimaryClick(event)) return;
        event.preventDefault();
        onView(index);
      }}
    >
      <Preview
        thumbnail={attachmentThumbnailUrl(host, token, sessionId, spec.id, size)}
        size={size}
        original={original}
        natural={natural}
        image={image}
        side={square}
        whole={whole}
        onShown={(url) => onShown(spec.id, url)}
      />
      {children}
    </a>
  );
}

interface PicturesProps {
  // The images of one message or call.
  specs: AttachmentSpec[];
  place: PicturePlace;
  // The text they were sent with.
  caption?: string;
  // What each picture is called, where that is not its file's name.
  nameOf?: (spec: AttachmentSpec) => string;
}

// Pictures in the transcript: one in a box of its shape, several in a grid of squares.
export function Pictures({ specs, place, caption, nameOf = (spec) => spec.filename }: PicturesProps) {
  const { host, token, sessionId } = useSessionContext();
  const phone = usePhoneLayout();
  const open = useOpenPictures();
  // What each tile shows, for the viewer to draw while an original loads.
  const shown = useRef(new Map<string, string>());
  if (specs.length === 0) return null;
  const { share } = pictureRoom(place, phone);
  const widest = (px: number) => `min(${px}px, ${share * 100}%)`;
  const tool = place === "tool" && styles.tool;

  const view = (index: number) => {
    const pictures = attachmentPictures(specs, host, token, sessionId).map((picture, at) => ({
      ...picture,
      name: nameOf(specs[at]),
      caption,
      previewUrl: shown.current.get(picture.key),
    }));
    open(pictures, index);
  };

  const show = (id: string, url: string | null) => {
    if (url) shown.current.set(id, url);
    else shown.current.delete(id);
  };

  if (specs.length === 1) {
    const box = pictureBox(pictureSize(specs[0]), place, phone);
    return (
      <PictureLink
        spec={specs[0]}
        index={0}
        name={nameOf(specs[0])}
        onView={view}
        onShown={show}
        className={cx(styles.box, tool)}
        style={{ width: widest(box.width), aspectRatio: `${box.width} / ${box.height}` }}
        cover={{ width: box.width * box.image.width, height: box.height * box.image.height }}
        image={box.image}
      >
        {box.cut ? (
          <span className={styles.cut} aria-hidden="true">
            <Icon name="expand" size={13} strokeWidth={2.2} />
          </span>
        ) : null}
      </PictureLink>
    );
  }

  const grid = pictureGrid(specs.length, place, phone);
  return (
    <div
      className={styles.grid}
      style={{ width: widest(grid.width), gridTemplateColumns: `repeat(${grid.columns}, minmax(0, 1fr))`, gap: PICTURE_GAP }}
    >
      {specs.slice(0, grid.shown).map((spec, index) => {
        const more = index === grid.shown - 1 ? grid.more : 0;
        return (
          <PictureLink
            key={spec.id}
            spec={spec}
            index={index}
            name={nameOf(spec)}
            onView={view}
            onShown={show}
            className={cx(styles.square, tool)}
            style={grid.lastRow?.index === index ? { gridColumnStart: grid.lastRow.column } : {}}
            cover={{ width: grid.side, height: grid.side }}
            square={grid.side}
            more={more}
          >
            {more > 0 ? (
              <span className={styles.more} aria-hidden="true">
                +{more}
              </span>
            ) : null}
          </PictureLink>
        );
      })}
    </div>
  );
}
