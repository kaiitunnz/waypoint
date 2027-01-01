"use client";

import { useCallback, useEffect, useRef } from "react";

import type { AskQuestionController } from "@waypoint/web-core/hooks/useAskQuestionState";

import { useMountedRef } from "@/lib/useMountedRef";

import { useReplyFailure } from "./useReplyFailure";

interface QuestionNoticeOptions {
  sessionId: string;
  openTerminal?: (() => void) | null;
  // Names a question's notice; other surfaces of the same ask share it.
  keyOf?: (toolUseId: string) => string;
  // Follows each reply the form sends, a notice's Retry included.
  track?: (request: Promise<boolean>) => void;
}

// What a question form's failed replies say: `onFailure` for the controller, and `wrap` so a
// notice goes once the answer changes, goes again or the screen is left.
export function useQuestionNotices({ sessionId, openTerminal, keyOf = (toolUseId) => toolUseId, track }: QuestionNoticeOptions) {
  const { report, dismiss } = useReplyFailure();
  const mounted = useMountedRef();
  const raised = useRef(new Set<string>());
  const name = useRef(keyOf);
  const follow = useRef(track);
  useEffect(() => {
    name.current = keyOf;
    follow.current = track;
  });
  useEffect(() => () => raised.current.forEach(dismiss), [dismiss]);

  const onFailure = useCallback(
    (error: unknown, toolUseId: string, sendAgain: () => Promise<boolean>, again: boolean) => {
      const key = name.current(toolUseId);
      const retry = mounted.current
        ? () => {
            const request = sendAgain();
            follow.current?.(request);
          }
        : undefined;
      if (retry) raised.current.add(key);
      report(error, key, { sessionId, openTerminal, retry, again });
    },
    [report, sessionId, openTerminal, mounted],
  );

  const wrap = useCallback(
    (controller: AskQuestionController): AskQuestionController => ({
      ...controller,
      updateDraft: (toolUseId, update) => {
        dismiss(name.current(toolUseId));
        controller.updateDraft(toolUseId, update);
      },
      answer: (toolUseId, text, answers) => {
        dismiss(name.current(toolUseId));
        const request = controller.answer(toolUseId, text, answers);
        follow.current?.(request);
        return request;
      },
      cancel: (toolUseId) => {
        dismiss(name.current(toolUseId));
        const request = controller.cancel(toolUseId);
        follow.current?.(request);
        return request;
      },
    }),
    [dismiss],
  );

  return { onFailure, wrap };
}
