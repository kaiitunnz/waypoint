"use client";

import { useImperativeHandle, useLayoutEffect, useRef, useState, type Ref } from "react";

import { ApiError, createMessageSchedule, isAuthError, postAction, runShell } from "@waypoint/web-core/api";
import type { BackendCatalog } from "@waypoint/web-core/backends";
import { ConnectCancelled, errorSentence } from "@waypoint/web-core/errors";
import type { useAttachments } from "@waypoint/web-core/hooks/useAttachments";
import type { OptimisticSends } from "@waypoint/web-core/hooks/useOptimisticSends";
import { reconcileUnsent } from "@waypoint/web-core/hooks/useUnsentMessages";
import { serverNow } from "@waypoint/web-core/serverClock";
import { composerAvailability, draftAfterFailedSend } from "@waypoint/web-core/session/send";
import type { SendMode } from "@waypoint/web-core/session/sendModes";
import { shellDraftOf } from "@waypoint/web-core/session/shellMode";
import { lastEventId, newMessageId, unsentStore, type UnsentMessage } from "@waypoint/web-core/session/unsentStore";
import { deliverInput, FollowUpError } from "@waypoint/web-core/sessionDelivery";
import type { EventRecord, SessionCommandInvocation, SessionRecord } from "@waypoint/web-core/types";

import { useErrorDialogs } from "@/components/errors/ErrorDialogs";
import { useSessionContext } from "@/components/session/SessionContext";
import type { Refusal } from "@/components/ui/ConfirmDialog";
import { useToast } from "@/components/ui/Toast";
import { handleAuthFailure } from "@/lib/auth";
import { useFailureToast } from "@/lib/useFailureToast";
import { useMountedRef } from "@/lib/useMountedRef";

import { useSendNotices } from "./useSendNotices";

interface Payload {
  mode: SendMode;
  text: string;
  shell?: boolean;
  command?: SessionCommandInvocation;
  attachmentIds: string[];
}

// The field as the send found it, and what it keeps once the payload is sent.
interface Origin {
  draft: string;
  rest: string;
}

// What the transcript does with a message that did not go out.
export interface UnsentRunner {
  retry: (message: UnsentMessage) => void;
  edit: (message: UnsentMessage) => void;
  // Whether the box takes the message's kind now, so its text can go back into it.
  canEdit: (message: UnsentMessage) => boolean;
}

// A `/` command may be taken over by the agent's plugin, which records no message to know it by.
function isTracked(payload: Payload): boolean {
  return payload.mode === "now" && (Boolean(payload.shell) || (!payload.command && !payload.text.startsWith("/")));
}

interface Options {
  host: string;
  token: string;
  sessionId: string;
  session: SessionRecord | null;
  catalog: BackendCatalog;
  draft: string;
  shell: boolean;
  // The command a shell field would run, null where it is blank.
  shellCommand: string | null;
  setDraft: (update: string | ((current: string) => string)) => void;
  // Keep the stored copy of the text out of a send in flight, and store it again at once when it did not go.
  holdDraft: () => void;
  releaseDraft: (sent: boolean, kept: string) => void;
  attachments: ReturnType<typeof useAttachments>;
  commandInvocation: (text: string) => SessionCommandInvocation | undefined;
  // False sends `/new` and `/fork` to the agent as text.
  controlCommands: boolean;
  resetCompletions: () => void;
  onPending: OptimisticSends["add"];
  onOpenSession: (sessionId: string) => void;
  onScheduled: () => void;
  // Nothing is sent while the session is held; typing goes on.
  held?: boolean;
  // The loaded events: a message that does not go out is kept after the newest.
  events: readonly EventRecord[];
  // What a message refused while the session waits for the person offers.
  blockedWayOut: () => Refusal["action"];
  unsentRunner?: Ref<UnsentRunner>;
  // A message's text went back into the box.
  onEdited: () => void;
}

const IDLE_QUEUED: Record<Exclude<SendMode, "now">, string> = {
  with_previous: "Queued for when idle",
  next_cycle: "Queued for the next idle cycle",
};

export function useComposerSend({
  host,
  token,
  sessionId,
  session,
  catalog,
  draft,
  shell,
  shellCommand,
  setDraft,
  holdDraft,
  releaseDraft,
  attachments,
  commandInvocation,
  controlCommands,
  resetCompletions,
  onPending,
  onOpenSession,
  onScheduled,
  held,
  events,
  blockedWayOut,
  unsentRunner,
  onEdited,
}: Options) {
  const { toast } = useToast();
  const { noteSend } = useSessionContext();
  const reportFailure = useFailureToast();
  const mounted = useMountedRef();
  const [sending, setSending] = useState(false);
  const [stopping, setStopping] = useState(false);
  const { connected, refuse } = useErrorDialogs();
  // The tray's files, uploaded or not.
  const ids = attachments.items.map((item) => item.localId).join(",");
  const notices = useSendNotices(sessionId, `${draft}\n${ids}`, blockedWayOut);
  // One send at a time, whatever starts it.
  const inFlight = useRef(false);
  const latest = useRef({ draft, shell });
  useLayoutEffect(() => {
    latest.current = { draft, shell };
  });

  const canSend =
    !composerAvailability(session, catalog).disabled &&
    !sending &&
    !held &&
    (shell
      ? shellCommand !== null
      : !attachments.uploading && (draft.trim() !== "" || attachments.readyIds.length > 0));

  const connect = <T,>(run: () => Promise<T>) => connected(run, { verb: "send", targetId: session?.launch_target_id });

  function deliver(payload: Omit<Payload, "mode">, clientId: string | undefined) {
    return connect(async () => {
      if (payload.shell) {
        await runShell(host, token, sessionId, payload.text, clientId);
        return { openSessionId: null };
      }
      return deliverInput({
        host,
        token,
        sessionId,
        session,
        catalog,
        text: payload.text,
        command: payload.command,
        attachments: payload.attachmentIds.length ? payload.attachmentIds : undefined,
        controlCommands,
        clientId,
      });
    });
  }

  // The person has left this session: name where the message was going.
  function reportAway(error: unknown) {
    if (error instanceof ConnectCancelled) return;
    const opened = error instanceof FollowUpError ? error.sessionId : undefined;
    toast({
      message: `Not sent to ${opened ? "the new session" : (session?.title ?? "the session")}: ${errorSentence(error, "Couldn't send the message")}`,
      tone: "error",
      action: opened ? { label: "Open session", onSelect: () => onOpenSession(opened) } : undefined,
    });
  }

  // True where the message stays in the chat, marked; else its text is the box's again.
  function fail(error: unknown, payload: Payload, origin: Origin, message: UnsentMessage | null, id: string): boolean {
    if (isAuthError(error)) {
      if (message) unsentStore.drop(host, sessionId, message.id);
      handleAuthFailure();
      return false;
    }
    // No answer at all, so the message may or may not have arrived.
    const lost = !(error instanceof ApiError || error instanceof FollowUpError || error instanceof ConnectCancelled);
    if (!mounted.current) {
      if (message) unsentStore.keep(host, sessionId, message.id);
      reportAway(error);
      return message !== null;
    }
    const { draft: current, shell: shelled } = latest.current;
    // A command and a message never share the box.
    const mixed = current !== "" && shelled !== Boolean(payload.shell);
    const queued = payload.mode !== "now";
    const title = queued ? "Message not queued" : payload.shell ? "Command not run" : "Message not sent";
    const doubt = queued
      ? "The message may not be queued."
      : payload.shell
        ? "The command may not have run."
        : "The message may not have arrived.";
    if (message && (lost || (mixed && !(error instanceof ConnectCancelled)))) {
      unsentStore.keep(host, sessionId, message.id);
      attachments.release(payload.attachmentIds);
      if (!lost) notices.failed(error, { title, after: doubt });
      return true;
    }
    if (message) unsentStore.drop(host, sessionId, message.id);
    const after = draftAfterFailedSend({
      immediate: !queued,
      sent: payload.shell ? shellDraftOf({ shell: true, text: payload.text }) : payload.text,
      current,
      before: origin.draft,
      kept: origin.rest,
    });
    if (after.draft !== current) setDraft(after.draft);
    if (error instanceof FollowUpError) {
      const opened = error.sessionId;
      refuse({
        title: "Not sent to the new session",
        detail: errorSentence(error, "Couldn't send the message"),
        action: { label: "Open session", onSelect: () => onOpenSession(opened) },
      });
    } else if (!(error instanceof ConnectCancelled)) {
      const retry = () => runRef.current(payload, { draft: after.draft, rest: after.rest }, id);
      notices.failed(error, { title, after: doubt, retry });
    }
    return false;
  }
  async function run(payload: Payload, origin: Origin, retried?: string) {
    if (inFlight.current) return;
    inFlight.current = true;
    setSending(true);
    notices.clear();
    holdDraft();
    // The text has left the box for good: delivered, or kept in the chat.
    let gone = false;
    const immediate = payload.mode === "now";
    const sent = attachments.items.flatMap((item) =>
      item.spec && payload.attachmentIds.includes(item.spec.id) ? [item.spec] : [],
    );
    // Kept over a Retry, so the server takes the request once.
    const id = retried ?? newMessageId();
    const message: UnsentMessage | null = isTracked(payload)
      ? {
          id,
          text: payload.text,
          shell: Boolean(payload.shell),
          at: serverNow(),
          after: lastEventId(events),
          files: sent.length,
          attachments: sent.length ? sent : undefined,
        }
      : null;
    if (message) unsentStore.begin(host, sessionId, message);
    // Leaving the page keeps the files a request names; `letGo` frees them where it failed.
    const letGo = attachments.hold(payload.attachmentIds);
    let settle: ((echoes: boolean) => void) | null = null;
    if (immediate) {
      setDraft(origin.rest);
      resetCompletions();
      // The server records a command as the human's message itself.
      if (payload.shell) noteSend?.();
      else settle = onPending(payload.text, sent);
    }
    try {
      if (immediate) {
        const { openSessionId } = await deliver(payload, id);
        gone = true;
        if (message) unsentStore.drop(host, sessionId, message.id);
        attachments.release(payload.attachmentIds);
        // A control command's text lands in the other session, not this one.
        settle?.(!openSessionId);
        if (openSessionId) {
          if (mounted.current) onOpenSession(openSessionId);
          // The person has moved on: offer the new session instead of taking them there.
          else {
            toast({
              message: `New session from ${session?.title ?? "the session you left"}`,
              action: { label: "Open session", onSelect: () => onOpenSession(openSessionId) },
            });
          }
        }
      } else {
        await connect(() =>
          createMessageSchedule(host, token, sessionId, payload.text, {
            submit: true,
            trigger: "idle",
            idleBatchMode: payload.mode as Exclude<SendMode, "now">,
            command: payload.command ?? null,
            attachments: payload.attachmentIds,
          }),
        );
        gone = true;
        // An idle session takes it at once.
        if (payload.mode === "with_previous" && session?.status === "idle") noteSend?.();
        setDraft((current) => (current === origin.draft ? origin.rest : current));
        resetCompletions();
        attachments.release(payload.attachmentIds);
        toast({ message: IDLE_QUEUED[payload.mode as Exclude<SendMode, "now">] });
        onScheduled();
      }
    } catch (error) {
      settle?.(false);
      gone = fail(error, payload, origin, message, id);
      if (!gone) letGo();
    } finally {
      inFlight.current = false;
      setSending(false);
      releaseDraft(gone, origin.rest);
    }
  }
  const runRef = useRef(run);

  function edit(message: UnsentMessage) {
    const { draft: current, shell: shelled } = latest.current;
    if (inFlight.current || (current !== "" && shelled !== message.shell)) return;
    const typed = shelled ? current.slice(1) : current;
    setDraft(shellDraftOf({ shell: message.shell, text: [message.text, typed].filter(Boolean).join("\n") }));
    message.attachments?.forEach(attachments.referenceExisting);
    if (message.files > (message.attachments?.length ?? 0)) {
      toast({ key: `unsent-files:${sessionId}`, message: "Attach the files again." });
    }
    unsentStore.drop(host, sessionId, message.id);
    onEdited();
  }

  // Goes out again under its own id, beside whatever the box holds; any failure leaves it in the chat.
  async function resend(message: UnsentMessage) {
    if (inFlight.current || held) return;
    const files = message.attachments ?? [];
    // Files are not kept across a reload, so the person attaches them again.
    if (message.files > files.length) {
      const { draft: current, shell: shelled } = latest.current;
      if (current === "" || shelled === message.shell) return edit(message);
      toast({ key: `unsent-files:${sessionId}`, message: "Empty the message box first." });
      return;
    }
    inFlight.current = true;
    setSending(true);
    notices.clear();
    let settle: ((echoes: boolean) => void) | null = null;
    try {
      // One that arrived, though its answer did not, leaves here and is not sent again.
      await reconcileUnsent(host, token, sessionId);
      if (!unsentStore.resend(host, sessionId, message.id)) return;
      if (message.shell) noteSend?.();
      else settle = onPending(message.text, files);
      const attachmentIds = files.map((file) => file.id);
      await deliver({ text: message.text, shell: message.shell, attachmentIds }, message.id);
      unsentStore.drop(host, sessionId, message.id);
      settle?.(true);
    } catch (error) {
      settle?.(false);
      unsentStore.keep(host, sessionId, message.id);
      if (isAuthError(error)) handleAuthFailure();
      else if (!mounted.current) reportAway(error);
      else if (!(error instanceof ConnectCancelled)) {
        const what = message.shell ? "Command not run" : "Message not sent";
        notices.failed(error, { title: what, after: `${what}.`, retry: () => void resendRef.current(message) });
      }
    } finally {
      inFlight.current = false;
      setSending(false);
    }
  }
  const resendRef = useRef(resend);
  // A Retry pressed later sends with the session as it is then.
  useLayoutEffect(() => {
    runRef.current = run;
    resendRef.current = resend;
  });
  useImperativeHandle(unsentRunner, () => ({
    retry: (message) => void resend(message),
    edit,
    canEdit: (message) => latest.current.draft === "" || latest.current.shell === message.shell,
  }));

  return {
    canSend,
    sending,
    stopping,
    send: (mode: SendMode) => {
      if (!canSend) return;
      if (shell && shellCommand !== null) {
        void run({ mode: "now", text: shellCommand, shell: true, attachmentIds: [] }, { draft, rest: "" });
        return;
      }
      const text = draft.trim();
      const attachmentIds = attachments.readyIds;
      const payload = { mode, text, command: commandInvocation(text), attachmentIds };
      void run(payload, { draft, rest: "" });
    },
    stop: async () => {
      if (stopping) return;
      setStopping(true);
      try {
        await postAction(host, token, sessionId, "interrupt");
      } catch (error) {
        reportFailure(error, "failed to interrupt");
      } finally {
        setStopping(false);
      }
    },
  };
}
