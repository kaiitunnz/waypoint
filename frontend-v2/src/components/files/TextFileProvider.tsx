"use client";

import { createContext, useCallback, useContext, type AnchorHTMLAttributes, type ComponentType, type ReactNode } from "react";

import { opensAsText } from "@waypoint/web-core/attachments";

import { inPlaceLinkProps, overlayTriggerProps } from "@/components/ui/overlayTrigger";
import { useToast } from "@/components/ui/Toast";
import { useLazyOverlay } from "@/components/ui/useLazyOverlay";

import type { TextFileWindowProps } from "./TextFileWindow";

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

const loadWindow = () => import("./TextFileWindow");
const windowTriggerProps = overlayTriggerProps(loadWindow);

interface Shown {
  Window: ComponentType<TextFileWindowProps>;
  file: TextFile;
}

export function TextFileProvider({ children }: { children: ReactNode }) {
  const { toast } = useToast();
  const { shown, open, close } = useLazyOverlay<Shown>({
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

// Link props for a stored file that reads as text; null for any other.
export function useTextFileLink(): (file: TextFile) => AnchorHTMLAttributes<HTMLAnchorElement> | null {
  const open = useContext(OpenContext);
  return (file) => (opensAsText(file.name) ? inPlaceLinkProps(windowTriggerProps, () => open(file)) : null);
}
