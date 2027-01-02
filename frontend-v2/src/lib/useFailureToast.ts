"use client";

import { useCallback } from "react";

import { isAuthError } from "@waypoint/web-core/api";
import { ConnectCancelled, errorSentence } from "@waypoint/web-core/errors";

import { useToast } from "@/components/ui/Toast";

// Toasts a failed request, unless its sign-in was refused.
export function useFailureToast(): (error: unknown, fallback: string) => void {
  const { toast } = useToast();
  return useCallback(
    (error, fallback) => {
      if (error instanceof ConnectCancelled) return;
      if (!isAuthError(error)) toast({ message: errorSentence(error, fallback), tone: "error" });
    },
    [toast],
  );
}
