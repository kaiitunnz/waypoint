"use client";

import { useCallback } from "react";

import { isAuthError, renameServer } from "@waypoint/web-core/api";
import { errorSentence, titledSentence } from "@waypoint/web-core/errors";
import { serverStore } from "@waypoint/web-core/servers";

import { useToast } from "@/components/ui/Toast";

export const RENAME_FAILED = "Couldn't rename the server";

// Gives a server a name asked for on a form that has gone: one it does not take is said with Retry.
export function useGiveServerName() {
  const { toast } = useToast();
  return useCallback(
    async function give(host: string, token: string, name: string) {
      try {
        serverStore.identify(token, await renameServer(host, token, name));
      } catch (error) {
        if (isAuthError(error)) return;
        toast({
          key: "server-name",
          message: titledSentence(RENAME_FAILED, errorSentence(error, RENAME_FAILED)),
          tone: "error",
          action: { label: "Retry", onSelect: () => void give(host, token, name) },
        });
      }
    },
    [toast],
  );
}
