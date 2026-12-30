"use client";

import { useState, type ReactNode } from "react";

import { pictureSize, tileFit, type Size } from "@waypoint/web-core/pictures";

interface TileImageProps {
  src: string;
  // Shown instead when `src` fails, as a thumbnail that does not exist.
  fallback?: string;
  // The picture's size, where known, until the image has loaded.
  known?: { width?: number | null; height?: number | null };
  side: number;
  // Stands for a picture that will not load.
  missing?: ReactNode;
  // The `socketOpens` of the stream the picture came by: one that would not load is tried again after the next.
  retry?: number;
  className?: string;
}

export function TileImage({ src, fallback, known, side, missing, retry = 0, className }: TileImageProps) {
  // Both are kept by URL, so a new `src` starts again.
  const [failed, setFailed] = useState<{ since: number; urls: ReadonlySet<string> }>(() => ({ since: retry, urls: new Set() }));
  const [loaded, setLoaded] = useState<{ url: string; size: Size } | null>(null);
  const shown = [src, fallback].find((url) => url && !failed.urls.has(url));
  if (!shown) {
    if (failed.since !== retry) setFailed({ since: retry, urls: new Set() });
    return missing ?? null;
  }
  // The image drawn decides: a thumbnail is smaller than its picture.
  const drawn = loaded?.url === shown ? loaded.size : known ? pictureSize(known) : null;
  const { fit, position } = tileFit(drawn, side);
  return (
    // A blob or token-query URL: next/image cannot optimise it.
    // eslint-disable-next-line @next/next/no-img-element
    <img
      className={className}
      src={shown}
      alt=""
      loading="lazy"
      draggable={false}
      style={{ objectFit: fit, objectPosition: position }}
      onLoad={(event) => setLoaded({ url: shown, size: { width: event.currentTarget.naturalWidth, height: event.currentTarget.naturalHeight } })}
      onError={() => setFailed(({ since, urls }) => ({ since, urls: new Set(urls).add(shown) }))}
    />
  );
}
