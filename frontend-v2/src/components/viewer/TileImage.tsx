"use client";

import { useState, type ReactNode } from "react";

import { pictureSize, tileFit, type Size } from "@waypoint/web-core/pictures";

interface TileImageProps {
  src: string;
  // Shown instead when `src` fails, as a thumbnail that does not exist.
  fallback?: string;
  // The picture's size, where known; else the loaded image's.
  known?: { width?: number | null; height?: number | null };
  // The tile's side in CSS pixels.
  side: number;
  // Stands for a picture that will not load.
  missing?: ReactNode;
  className?: string;
}

// A picture on a square tile: cut from its start, and never enlarged past its own pixels.
export function TileImage({ src, fallback, known, side, missing, className }: TileImageProps) {
  const [failed, setFailed] = useState(0);
  const [loaded, setLoaded] = useState<Size | null>(null);
  const shown = failed === 0 ? src : fallback;
  if (!shown || failed > 1 || (failed === 1 && fallback === src)) return missing ?? null;
  const { fit, position } = tileFit((known && pictureSize(known)) ?? loaded, side);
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
      onLoad={(event) => setLoaded({ width: event.currentTarget.naturalWidth, height: event.currentTarget.naturalHeight })}
      onError={() => setFailed((count) => count + 1)}
    />
  );
}
