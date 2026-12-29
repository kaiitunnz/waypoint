"use client";

import { useState, type ReactNode } from "react";

import { pictureSize, tileFit, type Size } from "@waypoint/web-core/pictures";

interface TileImageProps {
  src: string;
  // Shown instead when `src` fails, as a thumbnail that does not exist.
  fallback?: string;
  // The picture's size, where known, until the image has loaded.
  known?: { width?: number | null; height?: number | null };
  // The tile's side in CSS pixels.
  side: number;
  // Stands for a picture that will not load.
  missing?: ReactNode;
  className?: string;
}

// A picture on a square tile: cut from its start, and never enlarged past its own pixels.
export function TileImage({ src, fallback, known, side, missing, className }: TileImageProps) {
  // Both are kept by URL, so a new `src` starts again.
  const [failed, setFailed] = useState<ReadonlySet<string>>(() => new Set());
  const [loaded, setLoaded] = useState<{ url: string; size: Size } | null>(null);
  const shown = [src, fallback].find((url) => url && !failed.has(url));
  if (!shown) return missing ?? null;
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
      onError={() => setFailed((urls) => new Set(urls).add(shown))}
    />
  );
}
