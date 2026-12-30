import type { KeyboardEvent, MouseEvent } from "react";

import { pictureTriggerProps, useOpenPictures } from "./PictureViewerProvider";

// Makes an <img> itself open the viewer on its one picture, so nothing around it changes. `source` is
// null where the image opens nothing.
export function useImageTrigger(source: { url: string; name: string } | null) {
  const open = useOpenPictures();
  if (!source) return {};
  const view = (image: HTMLImageElement) =>
    open([{ ...source, key: source.url, previewUrl: source.url, width: image.naturalWidth || null, height: image.naturalHeight || null }], 0);
  return {
    ...pictureTriggerProps,
    role: "button",
    tabIndex: 0,
    "aria-haspopup": "dialog" as const,
    style: { cursor: "zoom-in" },
    onClick: (event: MouseEvent<HTMLImageElement>) => view(event.currentTarget),
    onKeyDown: (event: KeyboardEvent<HTMLImageElement>) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      view(event.currentTarget);
    },
  };
}
