"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { answerAskQuestion, cancelAskQuestion, isAuthError } from "../api";
import { isAgentNotReady, retryWhileNotReady, type RetryOptions } from "../pendingAskActions";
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

// Why the last request for a question failed. `notReady`: the agent had not
// opened its dialog yet, so trying again shortly can succeed.
export interface AskFailure {
  operation: AskOperation;
  notReady: boolean;
  message: string;
}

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
  failure: (toolUseId: string) => AskFailure | null;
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
  // Gets every failure without `retry`; with it, only auth failures.
  onRequestError: (error: unknown, fallback: string) => void;
  // With `retry`, takes each failure in place of keeping it on the question.
  onFailure?: (error: unknown, toolUseId: string, sendAgain: () => void) => void;
  // Retry while the agent is not ready, and keep other failures on the
  // question rather than reporting them.
  retry?: boolean;
}

export function askFailure(error: unknown, operation: AskOperation, fallback: string): AskFailure {
  return {
    operation,
    notReady: isAgentNotReady(error),
    message: error instanceof Error ? error.message : fallback,
  };
}

export type AskRequestResult =
  // A request for this question was already in flight.
  | { status: "busy" }
  | { status: "sent" }
  // `failure` is null when the error went to onRequestError.
  | { status: "failed"; failure: AskFailure | null; error?: unknown };

export interface AskRequestPolicy {
  operation: AskOperation;
  fallback: string;
  retry: boolean;
  onStart: () => void;
  onRequestError: (error: unknown, fallback: string) => void;
  retryOptions?: RetryOptions;
}

// Sends one request for a question, holding `inFlight` across every retry. With
// `retry`, a not-ready agent is retried and every failure but an auth error is
// returned to keep on the question; without it, every failure is reported.
export async function sendAskRequest(
  inFlight: Set<string>,
  toolUseId: string,
  request: () => Promise<void>,
  { operation, fallback, retry, onStart, onRequestError, retryOptions }: AskRequestPolicy,
): Promise<AskRequestResult> {
  if (inFlight.has(toolUseId)) return { status: "busy" };
  inFlight.add(toolUseId);
  onStart();
  try {
    await (retry ? retryWhileNotReady(request, retryOptions) : request());
    return { status: "sent" };
  } catch (error) {
    if (retry && !isAuthError(error)) return { status: "failed", failure: askFailure(error, operation, fallback), error };
    onRequestError(error, fallback);
    return { status: "failed", failure: null };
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
  retry = false,
}: AskQuestionStateOptions): AskQuestionController {
  const [drafts, setDrafts] = useState<Record<string, AskDraft>>({});
  const [operations, setOperations] = useState<Record<string, AskOperation>>({});
  const [retrying, setRetrying] = useState<Record<string, boolean>>({});
  const [failures, setFailures] = useState<Record<string, AskFailure>>({});
  const inFlight = useRef<Set<string>>(new Set());
  useEffect(() => {
    setDrafts({});
    setOperations({});
    setRetrying({});
    setFailures({});
    inFlight.current.clear();
  }, [sessionId]);

  const evidence = useMemo(() => indexAskQuestionEvidence(events), [events]);

  const run = useCallback(
    async function attempt(
      toolUseId: string,
      operation: AskOperation,
      request: () => Promise<void>,
      fallback: string,
    ): Promise<boolean> {
      const result = await sendAskRequest(inFlight.current, toolUseId, request, {
        operation,
        fallback,
        retry,
        onRequestError,
        onStart: () => {
          setOperations((current) => ({ ...current, [toolUseId]: operation }));
          setFailures((current) => withoutKey(current, toolUseId));
        },
        retryOptions: { onRetry: () => setRetrying((current) => ({ ...current, [toolUseId]: true })) },
      });
      if (result.status === "busy") return false;
      setOperations((current) => withoutKey(current, toolUseId));
      setRetrying((current) => withoutKey(current, toolUseId));
      if (result.status === "sent") {
        setDrafts((current) => withoutKey(current, toolUseId));
        return true;
      }
      const { failure } = result;
      if (failure && onFailure) {
        onFailure(result.error, toolUseId, () => void attempt(toolUseId, operation, request, fallback));
      } else if (failure) setFailures((current) => ({ ...current, [toolUseId]: failure }));
      return false;
    },
    [onRequestError, onFailure, retry],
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
      failure: (toolUseId) => failures[toolUseId] ?? null,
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
    [canReattach, drafts, evidence, failures, host, operations, reattach, retrying, run, sessionId, snapshot, token],
  );
}
