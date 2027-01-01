"use client";

import { useCallback, useEffect, useLayoutEffect, useRef } from "react";

import { useInboxBlock, type InboxBlockController } from "@waypoint/web-core/hooks/useInboxBlock";
import type { InboxBlock, InboxItem } from "@waypoint/web-core/types";

import { useReplyFailure } from "@/components/errors/useReplyFailure";
import { useToast } from "@/components/ui/Toast";
import { useShellData } from "@/lib/shell-data";
import { useMountedRef } from "@/lib/useMountedRef";

// A block's reply, whose failed save is said as every reply is: a notice with Retry, or a dialog
// where the server refused it.
export function useBlockReply(item: InboxItem, block: InboxBlock): InboxBlockController {
  const { host, token } = useShellData();
  const { toast } = useToast();
  const { report, dismiss } = useReplyFailure();
  const key = `inbox:${item.id}:${block.id}`;
  const mounted = useMountedRef();
  // Retry sends what the editor holds when it is pressed.
  const again = useRef<() => void>(() => {});
  const onSaveFailure = useCallback(
    (error: unknown) =>
      report(error, key, { sessionId: item.from_session_id, openTerminal: null, retry: mounted.current ? () => again.current() : undefined }),
    [report, key, item.from_session_id, mounted],
  );
  const onUploadFailure = useCallback((message: string) => toast({ message, tone: "error" }), [toast]);
  const controller = useInboxBlock({ host, token, item, block, onSaveFailure, onUploadFailure });

  const save = useCallback(() => {
    dismiss(key);
    return controller.save();
  }, [controller, dismiss, key]);
  useLayoutEffect(() => {
    again.current = () => void save();
  });
  // The notice goes with the editor it would send.
  useEffect(() => {
    if (!controller.editing) dismiss(key);
  }, [controller.editing, dismiss, key]);
  useEffect(() => () => dismiss(key), [dismiss, key]);

  return { ...controller, save };
}
