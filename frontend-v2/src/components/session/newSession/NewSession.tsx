"use client";

import dynamic from "next/dynamic";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

import { seedRecentCwdsFromHistory } from "@waypoint/web-core/launch/folders";
import type { SessionRecord } from "@waypoint/web-core/types";

import { Icon } from "@/components/ui/Icon";
import { IconButton } from "@/components/ui/IconButton";
import { useToast } from "@/components/ui/Toast";
import { usePointerUI } from "@/lib/layout";
import { useSessionsData, useShellData } from "@/lib/shell-data";

// A page opened before a redeploy can no longer fetch the chunk: it closes the form and says why.
function LauncherUnavailable({ onClose }: { onClose: () => void }) {
  const { toast } = useToast();
  const reported = useRef(false);
  useEffect(() => {
    if (reported.current) return;
    reported.current = true;
    toast({ message: "Couldn't load the new session form. Reload the page.", tone: "error" });
    onClose();
  }, [toast, onClose]);
  return null;
}

// The form's code and its reads (`/api/me`, the session's variables) load on first use.
const SessionLauncher = dynamic(
  () => import("./SessionLauncher").catch(() => ({ default: LauncherUnavailable })),
  { ssr: false },
);

// The launch form over the session screen. Its state lives with the screen, so the form outlives the rail's
// drawer and the touch sheet that opened it; render `launcher` once. `fallbackFocus` finds where the focus goes
// when the form closes and the button that opened it has gone with its drawer or sheet.
export function useNewSession(
  session: SessionRecord | null,
  fallbackFocus: () => HTMLElement | null,
): { open: (() => void) | null; launcher: ReactNode } {
  const { host } = useShellData();
  const { sessions, schedules } = useSessionsData();
  const [opened, setOpened] = useState(false);
  const returnFocus = useRef<HTMLElement | null>(null);
  const open = useCallback(() => {
    // Folders the server knows join the recent folders, as on the home.
    if (sessions) seedRecentCwdsFromHistory(host, sessions, schedules);
    returnFocus.current = fallbackFocus();
    setOpened(true);
  }, [host, sessions, schedules, fallbackFocus]);
  const launcher =
    opened && session ? <SessionLauncher session={session} returnFocus={returnFocus} onClose={() => setOpened(false)} /> : null;
  return { open: session ? open : null, launcher };
}

// A quiet icon button; the brass stays with the form's Launch. It waits for the session to load.
export function NewSessionButton({ onNewSession }: { onNewSession: (() => void) | null }) {
  const small = usePointerUI();
  return (
    <IconButton
      label="New session"
      size={small ? "sm" : "md"}
      disabled={onNewSession === null}
      onClick={(event) => {
        // Safari does not focus a clicked button, and the form returns the focus to what held it.
        event.currentTarget.focus();
        onNewSession?.();
      }}
    >
      <Icon name="plus" size={small ? 18 : 20} />
    </IconButton>
  );
}
