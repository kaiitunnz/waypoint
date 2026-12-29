"use client";

import { usePathname } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ComponentType, type MouseEvent, type ReactNode } from "react";
import { flushSync } from "react-dom";

import { createHistoryLayer, type HistoryLayer } from "@waypoint/web-core/historyLayer";
import type { Picture } from "@waypoint/web-core/pictures";

import { useToast } from "@/components/ui/Toast";

import type { PictureViewerProps } from "./PictureViewer";

type Open = (pictures: Picture[], index: number) => void;

interface Shown {
  pictures: Picture[];
  index: number;
  // The route it opened over.
  route: string;
  // One per opening, so a viewer opened again starts over.
  id: number;
}

const OpenContext = createContext<Open>(() => {});
const IsOpenContext = createContext(false);

export const useOpenPictures = () => useContext(OpenContext);
// Whether the viewer covers the page.
export const usePicturesOpen = () => useContext(IsOpenContext);

// The viewer's code is fetched when it is first wanted, not with the page.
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
  const [shown, setShown] = useState<Shown | null>(null);
  const [Viewer, setViewer] = useState<ComponentType<PictureViewerProps> | null>(null);
  const layer = useRef<HistoryLayer | null>(null);
  // An opening under way or showing: a second tap does nothing.
  const busy = useRef(false);
  // URLs made for the viewer from the files it was given: a send can revoke the tray's under it.
  const made = useRef<string[]>([]);
  const openings = useRef(0);
  const pathname = usePathname();
  const route = useRef(pathname);
  const { toast } = useToast();

  const release = useCallback(() => {
    for (const url of made.current) URL.revokeObjectURL(url);
    made.current = [];
  }, []);
  // Synchronous, so the focus goes back inside the tap that closed: iOS raises the keyboard only then.
  const dismiss = useCallback(() => {
    busy.current = false;
    flushSync(() => setShown(null));
    release();
  }, [release]);
  const close = useCallback(() => {
    dismiss();
    layer.current?.close();
  }, [dismiss]);

  // A route change under it (a session picked elsewhere) takes it down.
  if (shown && shown.route !== pathname) setShown(null);
  useEffect(() => {
    route.current = pathname;
    busy.current = false;
    release();
    // The entry under it is no longer current, so this leaves history alone.
    layer.current?.close();
  }, [pathname, release]);

  const open = useCallback<Open>(
    (pictures, index) => {
      if (busy.current || pictures.length === 0) return;
      busy.current = true;
      const from = route.current;
      loadViewer().then(
        (loaded) => {
          if (route.current !== from) {
            busy.current = false;
            return;
          }
          layer.current ??= createHistoryLayer(window);
          layer.current.open(dismiss);
          const owned = pictures.map((picture) => {
            if (!picture.file) return picture;
            const url = URL.createObjectURL(picture.file);
            made.current.push(url);
            return { ...picture, url, previewUrl: url };
          });
          setViewer(() => loaded.PictureViewer);
          setShown({ pictures: owned, index, route: from, id: ++openings.current });
        },
        () => {
          busy.current = false;
          toast({ message: "Couldn't open the picture", tone: "error" });
        },
      );
    },
    [dismiss, toast],
  );

  return (
    <OpenContext.Provider value={open}>
      <IsOpenContext.Provider value={shown !== null}>
        {children}
        {shown && Viewer ? <Viewer key={shown.id} pictures={shown.pictures} start={shown.index} onClose={close} /> : null}
      </IsOpenContext.Provider>
    </OpenContext.Provider>
  );
}
