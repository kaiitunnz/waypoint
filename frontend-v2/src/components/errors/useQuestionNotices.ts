"use client";

import { useCallback } from "react";

import type { AskQuestionController } from "@waypoint/web-core/hooks/useAskQuestionState";

import { useLatestCallback } from "@/lib/useLatestCallback";

import { useReplyFailure } from "./useReplyFailure";

interface QuestionNoticeOptions {
  sessionId: string;
  openTerminal?: (() => void) | null;
  // Names the notice where other surfaces of the ask share it; else each question has its own.
  noticeKey?: string;
  // Follows each reply the form sends, a notice's Retry included.
  track?: (request: Promise<boolean>) => void;
}

// What a question form's failed replies say: `onFailure` for the controller, and `wrap` so a
// notice goes once the answer changes or goes again.
export function useQuestionNotices({ sessionId, openTerminal, noticeKey, track }: QuestionNoticeOptions) {
  const { report, dismiss } = useReplyFailure();
  const follow = useLatestCallback((request: Promise<boolean>) => track?.(request));

  const onFailure = useCallback(
    (error: unknown, toolUseId: string, sendAgain: () => Promise<boolean>, again: boolean) => {
      report(error, noticeKey ?? toolUseId, { sessionId, openTerminal, again, retry: () => follow(sendAgain()) });
    },
    [report, sessionId, openTerminal, noticeKey, follow],
  );

  const wrap = useCallback(
    (controller: AskQuestionController): AskQuestionController => ({
      ...controller,
      updateDraft: (toolUseId, update) => {
        dismiss(noticeKey ?? toolUseId);
        controller.updateDraft(toolUseId, update);
      },
      answer: (toolUseId, text, answers) => {
        dismiss(noticeKey ?? toolUseId);
        const request = controller.answer(toolUseId, text, answers);
        follow(request);
        return request;
      },
      cancel: (toolUseId) => {
        dismiss(noticeKey ?? toolUseId);
        const request = controller.cancel(toolUseId);
        follow(request);
        return request;
      },
    }),
    [dismiss, noticeKey, follow],
  );

  return { onFailure, wrap };
}
