"use client";

import { useCallback } from "react";

import { isAuthError, renameServer } from "@waypoint/web-core/api";
import { errorSentence, titledSentence } from "@waypoint/web-core/errors";
import type { ServerInfo } from "@waypoint/web-core/types";

import { useToast } from "@/components/ui/Toast";

// Gives a server a name asked for on a form that has closed: one it does not take is said with
// Retry. `onNamed` gets what the server then says of itself.
export function useGiveServerName() {
  const { toast } = useToast();
  return useCallback(
    async function give(host: string, token: string, name: string, onNamed: (info: ServerInfo) => void) {
      try {
        onNamed(await renameServer(host, token, name));
      } catch (error) {
        if (isAuthError(error)) return;
        const title = "Couldn't rename the server";
        toast({
          key: "server-name",
          message: titledSentence(title, errorSentence(error, title)),
          tone: "error",
          action: { label: "Retry", onSelect: () => void give(host, token, name, onNamed) },
        });
      }
    },
    [toast],
  );
}
