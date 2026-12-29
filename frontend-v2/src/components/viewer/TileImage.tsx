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
  className?: string;
}

export function TileImage({ src, fallback, known, side, missing, className }: TileImageProps) {
  // Both are kept by URL, so a new `src` starts again.
  const [failed, setFailed] = useState<ReadonlySet<string>>(() => new Set());
  const [loaded, setLoaded] = useState<{ url: string; size: Size } | null>(null);
  const shown = [src, fallback].find((url) => url && !failed.has(url));
  if (!shown) return missing ?? null;
  // The picture's own size decides where it is known: the cut of a very wide one can be smaller than a
  // tile its picture covers.
  const natural = (known ? pictureSize(known) : null) ?? (loaded?.url === shown ? loaded.size : null);
  const { fit, position } = tileFit(natural, side);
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
