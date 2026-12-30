"use client";

import { useState, type ReactNode } from "react";

import { cx } from "@/lib/cx";

import styles from "./FileThumb.module.css";
import { Icon } from "./Icon";

interface FileThumbProps {
  // The image to show, or null for a file without one.
  src: string | null;
  // Tried where `src` fails to load, as where there is no thumbnail.
  fallback?: string;
  // Stands for a file without an image.
  mark?: ReactNode;
  className?: string;
}

// Where neither `src` nor `fallback` loads, as for a deleted upload, the mark shows.
export function FileThumb({ src, fallback, mark = <Icon name="file" size={16} />, className }: FileThumbProps) {
  // Kept by URL, so a new `src` starts again.
  const [failed, setFailed] = useState<ReadonlySet<string>>(() => new Set());
  const shown = src ? [src, fallback].find((url) => url && !failed.has(url)) : undefined;
  if (shown) {
    return (
      // A blob or token-query URL: next/image cannot optimise it.
      // eslint-disable-next-line @next/next/no-img-element
      <img className={cx(styles.thumb, className)} src={shown} alt="" loading="lazy" onError={() => setFailed((urls) => new Set(urls).add(shown))} />
    );
  }
  return (
    <span className={cx(styles.tile, className)} aria-hidden="true">
      {mark}
    </span>
  );
}
