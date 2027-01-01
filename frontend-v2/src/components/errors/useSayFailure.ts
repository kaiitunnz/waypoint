"use client";

import { useCallback, useEffect, useRef } from "react";

import { isAuthError } from "@waypoint/web-core/api";
import { ConnectCancelled, errorSentence, refusalKind, type RefusalKind } from "@waypoint/web-core/errors";

import type { Refusal } from "@/components/ui/ConfirmDialog";
import { useToast } from "@/components/ui/Toast";
import { handleAuthFailure } from "@/lib/auth";
import { useMountedRef } from "@/lib/useMountedRef";

import { useErrorDialogs } from "./ErrorDialogs";

export interface FailureWords {
  // What was being done, for an error with no words of its own.
  fallback: string;
  // The dialog of a refusal, around its reason; null says nothing.
  refused: (kind: RefusalKind) => Omit<Refusal, "detail"> | null;
  // Names the notice of a failure.
  key: string;
  message: (detail: string) => string;
  retry?: () => void;
}

// Says a failed request: a dialog where the server refused it, a notice where it failed, and
// returns whether a notice went up. A notice with Retry leaves with the surface that raised it,
// whose input the Retry sends.
export function useSayFailure() {
  const { toast, dismiss } = useToast();
  const { refuse } = useErrorDialogs();
  const mounted = useMountedRef();
  const retrying = useRef(new Set<string>());
  useEffect(() => {
    const raised = retrying.current;
    return () => raised.forEach(dismiss);
  }, [dismiss]);

  return useCallback(
    (error: unknown, { fallback, refused, key, message, retry }: FailureWords): boolean => {
      if (error instanceof ConnectCancelled) return false;
      if (isAuthError(error)) {
        handleAuthFailure();
        return false;
      }
      const detail = errorSentence(error, fallback);
      const kind = refusalKind(error);
      if (kind) {
        const refusal = refused(kind);
        if (refusal) refuse({ ...refusal, detail });
        return false;
      }
      const again = mounted.current ? retry : undefined;
      if (again) retrying.current.add(key);
      else retrying.current.delete(key);
      toast({ key, tone: "error", message: message(detail), action: again && { label: "Retry", onSelect: again } });
      return true;
    },
    [toast, refuse, mounted],
  );
}
