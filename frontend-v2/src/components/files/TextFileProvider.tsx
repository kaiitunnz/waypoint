"use client";

import { createContext, useCallback, useContext, type AnchorHTMLAttributes, type ComponentType, type MouseEvent, type ReactNode } from "react";

import { opensAsText } from "@waypoint/web-core/attachments";
import { isPlainPrimaryClick } from "@waypoint/web-core/keyboard";

import { useToast } from "@/components/ui/Toast";
import { useLazyOverlay } from "@/components/ui/useLazyOverlay";

import type { TextFileWindowProps } from "./TextFileWindow";

// A file stored with a session.
export interface TextFile {
  host: string;
  token: string;
  sessionId: string;
  attachmentId: string;
  name: string;
}

const OpenContext = createContext<(file: TextFile) => void>(() => {});
const IsOpenContext = createContext(false);

export const useTextFileOpen = () => useContext(IsOpenContext);

// The window's code is fetched on first use.
const loadWindow = () => import("./TextFileWindow");

type Shown = TextFileWindowProps & { Window: ComponentType<TextFileWindowProps> };

export function TextFileProvider({ children }: { children: ReactNode }) {
  const { toast } = useToast();
  const { shown, open, close } = useLazyOverlay<Omit<Shown, "onClose">>({
    onError: () => toast({ message: "Couldn't open the file", tone: "error" }),
  });
  const openFile = useCallback((file: TextFile) => open(loadWindow, ({ TextFileWindow }) => ({ Window: TextFileWindow, file })), [open]);
  return (
    <OpenContext.Provider value={openFile}>
      <IsOpenContext.Provider value={shown !== null}>
        {children}
        {shown ? <shown.Window file={shown.file} onClose={close} /> : null}
      </IsOpenContext.Provider>
    </OpenContext.Provider>
  );
}

// Props for a link to a stored file: a plain click on one that reads as text opens it in place. Any
// other click, and any other file, keeps the link.
export function useTextFileLink(): (file: TextFile) => AnchorHTMLAttributes<HTMLAnchorElement> {
  const open = useContext(OpenContext);
  return (file) =>
    opensAsText(file.name)
      ? {
          "aria-haspopup": "dialog",
          // A press leaves the focus, and so the on-screen keyboard, where it is.
          onMouseDown: (event: MouseEvent) => {
            if (event.button === 0) event.preventDefault();
          },
          onPointerDown: () => void loadWindow().catch(() => {}),
          onClick: (event: MouseEvent) => {
            if (!isPlainPrimaryClick(event)) return;
            event.preventDefault();
            open(file);
          },
        }
      : {};
}
