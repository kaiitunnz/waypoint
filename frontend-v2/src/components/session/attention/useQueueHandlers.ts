"use client";

import { cancelHeldMessages, releaseHeldMessages } from "@waypoint/web-core/api";
import { sendNowOutcome, type QueueAction, type QueueItem } from "@waypoint/web-core/session/messageQueue";
import type { MessageSchedule } from "@waypoint/web-core/types";

import { useErrorDialogs } from "@/components/errors/ErrorDialogs";
import { useToast } from "@/components/ui/Toast";
import { useFailureToast } from "@/lib/useFailureToast";

import { useSessionContext } from "../SessionContext";
import type { QueueHandlers } from "./QueueList";

export interface ScheduledMessages {
  messages: MessageSchedule[];
  cancel: (id: string) => Promise<void>;
  // Resolves to whether the session held the message.
  sendNow: (id: string) => Promise<boolean>;
}

export function useQueueHandlers(scheduled: ScheduledMessages): QueueHandlers {
  const { host, token, sessionId, noteSend } = useSessionContext();
  const report = useFailureToast();
  const { connected } = useErrorDialogs();
  const { toast } = useToast();

  const run = async (request: () => Promise<void>, fallback: string) => {
    try {
      await request();
    } catch (error) {
      report(error, fallback);
    }
  };
  const release = (target: Parameters<typeof releaseHeldMessages>[2], fallback: string) =>
    run(async () => {
      await releaseHeldMessages(host, token, target);
      noteSend?.();
    }, fallback);
  const onAction = async (item: QueueItem, action: QueueAction) => {
    if (item.kind === "scheduled") {
      if (action === "cancel") await run(() => scheduled.cancel(item.id), "Could not cancel the message");
      if (action === "sendNow") {
        await run(async () => {
          const held = await connected(() => scheduled.sendNow(item.id), { verb: "send" });
          if (!held) noteSend?.();
          toast({ message: sendNowOutcome(held) });
        }, "Could not send the message");
      }
      return;
    }
    const target = { heldId: item.id };
    if (action === "release") await release(target, "Could not release the message");
    if (action === "cancel") await run(() => cancelHeldMessages(host, token, target), "Could not cancel the message");
  };
  return {
    onAction,
    onReleaseAll: () => release({ sessionId }, "Could not release the messages"),
    onCancelAll: () => run(() => cancelHeldMessages(host, token, { sessionId }), "Could not cancel the messages"),
  };
}
