"use client";

import type { ReactNode } from "react";

import { useKeyboardInsetVar } from "@waypoint/web-core/hooks/useKeyboardInsetVar";

import { TextFileProvider } from "@/components/files/TextFileProvider";
import { ToastProvider } from "@/components/ui/Toast";
import { PictureViewerProvider } from "@/components/viewer/PictureViewerProvider";
import { useToolColoursAttribute } from "@/lib/tool-colours";

import { AuthGate } from "./AuthGate";
import { FileDropGuard } from "./FileDropGuard";
import { ServerScope } from "./ServerScope";

export function Providers({ children }: { children: ReactNode }) {
  useToolColoursAttribute();
  useKeyboardInsetVar();
  return (
    <ServerScope>
      <ToastProvider>
        <PictureViewerProvider>
          <TextFileProvider>
            <FileDropGuard />
            <AuthGate>{children}</AuthGate>
          </TextFileProvider>
        </PictureViewerProvider>
      </ToastProvider>
    </ServerScope>
  );
}
