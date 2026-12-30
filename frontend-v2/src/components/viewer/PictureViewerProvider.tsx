"use client";

import { createContext, useCallback, useContext, useRef, type ComponentType, type MouseEvent, type ReactNode } from "react";

import type { Picture } from "@waypoint/web-core/pictures";

import { useToast } from "@/components/ui/Toast";
import { useLazyOverlay } from "@/components/ui/useLazyOverlay";

import type { PictureViewerProps } from "./PictureViewer";

type Open = (pictures: Picture[], index: number) => void;

interface Shown {
  Viewer: ComponentType<PictureViewerProps>;
  pictures: Picture[];
  index: number;
}

const OpenContext = createContext<Open>(() => {});
const IsOpenContext = createContext(false);

export const useOpenPictures = () => useContext(OpenContext);
export const useViewerOpen = () => useContext(IsOpenContext);

// The viewer's code is fetched on first use.
const loadViewer = () => import("./PictureViewer");

// For an element that opens the viewer: a press leaves the focus, and so the on-screen keyboard, where
// it is, and starts fetching the viewer.
export const pictureTriggerProps = {
  onMouseDown: (event: MouseEvent) => {
    if (event.button === 0) event.preventDefault();
  },
  onPointerDown: () => void loadViewer().catch(() => {}),
};

export function PictureViewerProvider({ children }: { children: ReactNode }) {
  // URLs made for the viewer from the files it was given: a send can revoke the tray's under it.
  const made = useRef<string[]>([]);
  const { toast } = useToast();
  const release = useCallback(() => {
    for (const url of made.current) URL.revokeObjectURL(url);
    made.current = [];
  }, []);
  const {
    shown,
    open: openOverlay,
    close,
  } = useLazyOverlay<Shown>({
    onError: () => toast({ message: "Couldn't open the picture", tone: "error" }),
    onClosed: release,
  });

  const open = useCallback<Open>(
    (pictures, index) => {
      if (pictures.length === 0) return;
      openOverlay(loadViewer, ({ PictureViewer }) => {
        const owned = pictures.map((picture) => {
          if (!picture.file) return picture;
          const url = URL.createObjectURL(picture.file);
          made.current.push(url);
          return { ...picture, url, previewUrl: url };
        });
        return { Viewer: PictureViewer, pictures: owned, index };
      });
    },
    [openOverlay],
  );

  return (
    <OpenContext.Provider value={open}>
      <IsOpenContext.Provider value={shown !== null}>
        {children}
        {shown ? <shown.Viewer pictures={shown.pictures} start={shown.index} onClose={close} /> : null}
      </IsOpenContext.Provider>
    </OpenContext.Provider>
  );
}
