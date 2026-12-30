"use client";

import { useCallback, useEffect, useState } from "react";

import { ApiError, fetchAttachmentPreview, isAuthError, type AttachmentPreview } from "../api";

// The most of a text file that shows in place; the server gives no more.
const TEXT_VIEW_MAX_BYTES = 200 * 1024;

export type AttachmentText =
  | { status: "loading" }
  | { status: "ready"; preview: AttachmentPreview }
  | { status: "gone" }
  | { status: "error"; message: string };

// What a failed read leaves showing; null where the sign-in has expired.
export function failedRead(reason: unknown): AttachmentText | null {
  if (isAuthError(reason)) return null;
  if (reason instanceof ApiError && reason.status === 404) return { status: "gone" };
  return { status: "error", message: reason instanceof Error ? reason.message : "failed to read the file" };
}

// Reads the part of a stored text file that shows in place.
export function readAttachmentText(host: string, token: string, sessionId: string, attachmentId: string, signal: AbortSignal) {
  return fetchAttachmentPreview(host, token, sessionId, attachmentId, { maxBytes: TEXT_VIEW_MAX_BYTES, signal });
}

interface AttachmentTextOptions {
  host: string;
  token: string;
  sessionId: string;
  attachmentId: string;
  // Must be stable.
  onAuthFailure: () => void;
}

// The head of a stored text file, read once per mount; `retry` reads it again after an error.
export function useAttachmentText({ host, token, sessionId, attachmentId, onAuthFailure }: AttachmentTextOptions) {
  const [state, setState] = useState<AttachmentText>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);
  const retry = useCallback(() => setAttempt((count) => count + 1), []);

  useEffect(() => {
    const controller = new AbortController();
    setState({ status: "loading" });
    readAttachmentText(host, token, sessionId, attachmentId, controller.signal)
      .then((preview) => {
        if (!controller.signal.aborted) setState({ status: "ready", preview });
      })
      .catch((reason) => {
        if (controller.signal.aborted) return;
        const failed = failedRead(reason);
        if (failed) setState(failed);
        else onAuthFailure();
      });
    return () => controller.abort();
  }, [host, token, sessionId, attachmentId, attempt, onAuthFailure]);

  return { state, retry };
}
