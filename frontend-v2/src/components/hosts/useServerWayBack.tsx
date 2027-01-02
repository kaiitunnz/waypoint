"use client";

import { useState, type ReactNode } from "react";

import { checkServer } from "@waypoint/web-core/hooks/useServerChecks";
import { pageDevice } from "@waypoint/web-core/hostPicker";
import { serverTrouble, type ServerTrouble } from "@waypoint/web-core/merged";

import { useToast } from "@/components/ui/Toast";
import type { ListedServer } from "@/lib/listed-servers";

import { AddServerDialog } from "./AddServerDialog";
import { EditServerDialog } from "./EditServerDialog";

// A server that never answers reads as unreachable after this long.
const CHECK_TIMEOUT_MS = 6000;

export interface WayBack extends ServerTrouble {
  label: "Retry" | "Sign in" | "Edit";
  busy: boolean;
  run: () => void;
}

const LABELS = { retry: "Retry", "sign-in": "Sign in", edit: "Edit" } as const;

export interface WayBackAsk {
  server: ListedServer;
  action: "sign-in" | "edit";
}

// What a server not heard from offers: asking it again, signing in, or changing its address.
// `ask` takes over the sign-in and address forms, for a caller inside a popover, which a dialog of
// its own would close.
export function useServerWayBack(ask?: (asked: WayBackAsk) => void): {
  wayBack: (server: ListedServer) => WayBack | null;
  dialogs: ReactNode;
} {
  const { toast } = useToast();
  const [asking, setAsking] = useState<ReadonlySet<string>>(new Set());
  const [open, setOpen] = useState<WayBackAsk | null>(null);

  async function retry({ saved, tag, data }: ListedServer) {
    const { key } = saved;
    setAsking((current) => new Set(current).add(key));
    data?.sessions.reconnect();
    const token = data?.shell.token ?? saved.token;
    const { reach } = await checkServer({ url: tag.host, token }, pageDevice().protocol, AbortSignal.timeout(CHECK_TIMEOUT_MS));
    // It may have come back since the first try.
    if (reach === "reachable") data?.sessions.reconnect();
    else toast({ message: `${saved.name} did not answer.`, tone: "error", key: `retry:${key}` });
    setAsking((current) => new Set([...current].filter((other) => other !== key)));
  }

  const wayBack = (server: ListedServer): WayBack | null => {
    const trouble = serverTrouble(server.standing, server.saved.name);
    if (!trouble) return null;
    const { action } = trouble;
    return {
      ...trouble,
      label: LABELS[action],
      busy: asking.has(server.saved.key),
      run: () => (action === "retry" ? void retry(server) : (ask ?? setOpen)({ server, action })),
    };
  };

  const close = () => setOpen(null);
  const saved = open?.server.saved;
  return {
    wayBack,
    dialogs:
      saved && open?.action === "sign-in" ? (
        <AddServerDialog start={{ url: saved.url, name: saved.name, serverKey: saved.key }} onClose={close} onConnected={close} />
      ) : saved && open?.action === "edit" ? (
        <EditServerDialog server={saved} onClose={close} />
      ) : null,
  };
}
