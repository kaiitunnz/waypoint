"use client";

import { useCallback, useEffect, useMemo, useRef } from "react";
import { useRouter } from "next/navigation";

import { ApiError, isAuthError } from "@waypoint/web-core/api";
import { ConnectCancelled, errorSentence, refusalKind } from "@waypoint/web-core/errors";

import { useToast } from "@/components/ui/Toast";
import { handleAuthFailure } from "@/lib/auth";
import { useMountedRef } from "@/lib/useMountedRef";

import { useErrorDialogs } from "./ErrorDialogs";

export interface FormFailure {
  // What was not done.
  title: string;
  // Sends the form again as it then stands; left out where the button already does.
  retry?: () => void;
}

// How the server's answer to a form's button is said: a dialog where it refused, with the way to
// the session in the way where it names one, and a notice where it failed. The form stays as it was.
export function useFormFailure(key: string) {
  const { toast, dismiss } = useToast();
  const { refuse } = useErrorDialogs();
  const router = useRouter();
  const mounted = useMountedRef();
  // A notice whose Retry sends this form goes with it.
  const retrying = useRef(false);
  const clear = useCallback(() => dismiss(key), [dismiss, key]);
  useEffect(
    () => () => {
      if (retrying.current) clear();
    },
    [clear],
  );
  const say = useCallback(
    (error: unknown, { title, retry }: FormFailure) => {
      if (error instanceof ConnectCancelled) return;
      if (isAuthError(error)) return handleAuthFailure();
      const detail = errorSentence(error, title);
      if (refusalKind(error)) {
        const blocking = error instanceof ApiError ? error.sessionId : null;
        refuse({ title, detail, action: blocking ? { label: "Open session", onSelect: () => router.push(`/session/${blocking}`) } : undefined });
        return;
      }
      const again = mounted.current ? retry : undefined;
      retrying.current = again !== undefined;
      const message = detail === `${title}.` ? detail : `${title}. ${detail}`;
      toast({ key, tone: "error", message, action: again && { label: "Retry", onSelect: again } });
    },
    [toast, refuse, router, mounted, key],
  );
  return useMemo(() => ({ say, clear }), [say, clear]);
}
