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
}

// What a question form's failed replies say: `onFailure` for the controller, and `wrap` so a
// notice goes once the answer changes, goes again or the screen is left.
export function useQuestionNotices({ sessionId, openTerminal, keyOf = (toolUseId) => toolUseId }: QuestionNoticeOptions) {
  const { report, dismiss } = useReplyFailure();
  const mounted = useMountedRef();
  const raised = useRef(new Set<string>());
  const name = useRef(keyOf);
  useEffect(() => {
    name.current = keyOf;
  });
  useEffect(() => () => raised.current.forEach(dismiss), [dismiss]);

  const onFailure = useCallback(
    (error: unknown, toolUseId: string, sendAgain: () => void) => {
      const key = name.current(toolUseId);
      const retry = mounted.current ? sendAgain : undefined;
      if (retry) raised.current.add(key);
      report(error, key, { sessionId, openTerminal, retry });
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
        return controller.answer(toolUseId, text, answers);
      },
      cancel: (toolUseId) => {
        dismiss(name.current(toolUseId));
        return controller.cancel(toolUseId);
      },
    }),
    [dismiss],
  );

  return { onFailure, wrap };
}
