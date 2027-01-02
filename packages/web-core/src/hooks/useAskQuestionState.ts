"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { answerAskQuestion, cancelAskQuestion, isAuthError } from "../api";
import { retryWhileNotReady, type RetryOptions } from "../pendingAskActions";
import {
  EMPTY_ASK_DRAFT,
  indexAskQuestionEvidence,
  resolveAskQuestion,
  type AskAnswerEntry,
  type AskDraft,
  type AskQuestionEvidence,
  type AskQuestionResolution,
} from "../session/askQuestion";
import { keepReturnedInput } from "../session/returnedInput";
import type { EventRecord, PendingQuestionsSnapshot } from "../types";

export type AskOperation = "send" | "cancel";

// Session-scoped question state shared by every surface that answers a
// question (transcript card, dock), so all show one draft and one request per
// question.
export interface AskQuestionController {
  // Null until the session's first snapshot arrives.
  snapshot: PendingQuestionsSnapshot | null;
  // What resolved each question, from every loaded event.
  evidence: AskQuestionEvidence;
  draft: (toolUseId: string) => AskDraft;
  updateDraft: (toolUseId: string, update: (draft: AskDraft) => AskDraft) => void;
  operation: (toolUseId: string) => AskOperation | null;
  // True while a request waits for the agent to be ready.
  retrying: (toolUseId: string) => boolean;
  answer: (toolUseId: string, text: string, answers: AskAnswerEntry[]) => Promise<boolean>;
  cancel: (toolUseId: string) => Promise<boolean>;
  resolution: (toolUseId: string) => AskQuestionResolution;
  canReattach: boolean;
  reattach: () => void;
}

interface AskQuestionStateOptions {
  host: string;
  token: string;
  sessionId: string;
  snapshot: PendingQuestionsSnapshot | null;
  events: EventRecord[];
  canReattach: boolean;
  reattach: () => void;
  // Gets every failure without `onFailure`; with it, only auth failures.
  onRequestError?: (error: unknown, fallback: string) => void;
  // Takes each failure, after retrying while the agent is not ready. `again`:
  // the request was sent from `sendAgain`.
  onFailure?: (error: unknown, toolUseId: string, sendAgain: () => Promise<boolean>, again: boolean) => void;
}

export type AskRequestResult =
  // A request for this question was already in flight.
  | { status: "busy" }
  | { status: "sent" }
  // `reported`: the error went to onRequestError.
  | { status: "failed"; reported: boolean; error: unknown };

export interface AskRequestPolicy {
  fallback: string;
  retry: boolean;
  onStart: () => void;
  onRequestError?: (error: unknown, fallback: string) => void;
  retryOptions?: RetryOptions;
}

// Sends one request for a question, holding `inFlight` across every retry. With
// `retry`, a not-ready agent is retried and every failure but an auth error is
// left to the caller; without it, every failure is reported.
export async function sendAskRequest(
  inFlight: Set<string>,
  toolUseId: string,
  request: () => Promise<void>,
  { fallback, retry, onStart, onRequestError, retryOptions }: AskRequestPolicy,
): Promise<AskRequestResult> {
  if (inFlight.has(toolUseId)) return { status: "busy" };
  inFlight.add(toolUseId);
  onStart();
  try {
    await (retry ? retryWhileNotReady(request, retryOptions) : request());
    return { status: "sent" };
  } catch (error) {
    if (retry && !isAuthError(error)) return { status: "failed", reported: false, error };
    onRequestError?.(error, fallback);
    return { status: "failed", reported: true, error };
  } finally {
    inFlight.delete(toolUseId);
  }
}

function withoutKey<T>(record: Record<string, T>, key: string): Record<string, T> {
  const next = { ...record };
  delete next[key];
  return next;
}

export function useAskQuestionState({
  host,
  token,
  sessionId,
  snapshot,
  events,
  canReattach,
  reattach,
  onRequestError,
  onFailure,
}: AskQuestionStateOptions): AskQuestionController {
  const [drafts, setDrafts] = useState<Record<string, AskDraft>>({});
  const [operations, setOperations] = useState<Record<string, AskOperation>>({});
  const [retrying, setRetrying] = useState<Record<string, boolean>>({});
  const inFlight = useRef<Set<string>>(new Set());
  useEffect(() => {
    setDrafts({});
    setOperations({});
    setRetrying({});
    inFlight.current.clear();
  }, [sessionId]);

  const evidence = useMemo(() => indexAskQuestionEvidence(events), [events]);

  const run = useCallback(
    async function attempt(
      toolUseId: string,
      operation: AskOperation,
      request: () => Promise<void>,
      fallback: string,
      again = false,
    ): Promise<boolean> {
      const result = await sendAskRequest(inFlight.current, toolUseId, request, {
        fallback,
        retry: onFailure !== undefined,
        onRequestError,
        onStart: () => setOperations((current) => ({ ...current, [toolUseId]: operation })),
        retryOptions: { onRetry: () => setRetrying((current) => ({ ...current, [toolUseId]: true })) },
      });
      if (result.status === "busy") return false;
      setOperations((current) => withoutKey(current, toolUseId));
      setRetrying((current) => withoutKey(current, toolUseId));
      if (result.status === "sent") {
        setDrafts((current) => withoutKey(current, toolUseId));
        return true;
      }
      if (!result.reported) onFailure?.(result.error, toolUseId, () => attempt(toolUseId, operation, request, fallback, true), again);
      return false;
    },
    [onRequestError, onFailure],
  );

  return useMemo<AskQuestionController>(
    () => ({
      snapshot,
      evidence,
      draft: (toolUseId) => drafts[toolUseId] ?? EMPTY_ASK_DRAFT,
      updateDraft: (toolUseId, update) =>
        setDrafts((current) => ({
          ...current,
          [toolUseId]: update(current[toolUseId] ?? EMPTY_ASK_DRAFT),
        })),
      operation: (toolUseId) => operations[toolUseId] ?? null,
      retrying: (toolUseId) => retrying[toolUseId] ?? false,
      answer: (toolUseId, text, answers) =>
        run(
          toolUseId,
          "send",
          () =>
            keepReturnedInput(host, sessionId, answerAskQuestion(host, token, sessionId, text, toolUseId, answers)),
          "failed to send answer",
        ),
      cancel: (toolUseId) =>
        run(
          toolUseId,
          "cancel",
          () => cancelAskQuestion(host, token, sessionId, toolUseId),
          "failed to cancel question",
        ),
      resolution: (toolUseId) => resolveAskQuestion(toolUseId, evidence),
      canReattach,
      reattach,
    }),
    [canReattach, drafts, evidence, host, operations, reattach, retrying, run, sessionId, snapshot, token],
  );
}
