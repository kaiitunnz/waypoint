"use client";

import { useCallback, useMemo } from "react";

import { ApiError } from "@waypoint/web-core/api";
import { titledSentence } from "@waypoint/web-core/errors";
import { sessionHref } from "@waypoint/web-core/shellNav";

import { useToast } from "@/components/ui/Toast";
import { useServerRouter } from "@/lib/server-router";
import { useShellData } from "@/lib/shell-data";

import { useSayFailure } from "./useSayFailure";

export interface FormFailure {
  // What was not done.
  title: string;
  // Sends the form again as it then stands; left out where the button already does.
  retry?: () => void;
}

// How the server's answer to a form's button is said: a dialog where it refused, with the way to
// the session in the way where it names one, and a notice where it failed. The form stays as it was.
export function useFormFailure(key: string) {
  const { dismiss } = useToast();
  const sayFailure = useSayFailure();
  const router = useServerRouter();
  const { serverRef } = useShellData();
  const clear = useCallback(() => dismiss(key), [dismiss, key]);
  const say = useCallback(
    (error: unknown, { title, retry }: FormFailure) => {
      const blocking = error instanceof ApiError ? error.sessionId : null;
      sayFailure(error, {
        fallback: title,
        refused: () => ({ title, action: blocking ? { label: "Open session", onSelect: () => router.push(sessionHref(blocking, serverRef)) } : undefined }),
        key,
        message: (detail) => titledSentence(title, detail),
        retry,
      });
    },
    [sayFailure, router, serverRef, key],
  );
  return useMemo(() => ({ say, clear }), [say, clear]);
}
