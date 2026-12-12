"use client";

import dynamic from "next/dynamic";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";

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
// when the form closes and the button that opened it has gone with its drawer or sheet. The form starts from the
// session's own record once it has loaded and from the live list's until then; where the backend knows no such
// session it is the home's form.
export function useNewSession(
  sessionId: string,
  session: SessionRecord | null,
  fallbackFocus: () => HTMLElement | null,
): { open: () => void; launcher: ReactNode } {
  const { host } = useShellData();
  const { sessions, schedules } = useSessionsData();
  const known = session ?? sessions?.find((item) => item.id === sessionId) ?? null;
  const latest = useRef({ known, sessions, schedules });
  useLayoutEffect(() => {
    latest.current = { known, sessions, schedules };
  });
  // The record the form opened on, which it keeps while the session streams on.
  const [opened, setOpened] = useState<{ session: SessionRecord | null } | null>(null);
  const returnFocus = useRef<HTMLElement | null>(null);
  const open = useCallback(() => {
    const now = latest.current;
    // Folders the server knows join the recent folders, as on the home.
    if (now.sessions) seedRecentCwdsFromHistory(host, now.sessions, now.schedules);
    returnFocus.current = fallbackFocus();
    setOpened({ session: now.known });
  }, [host, fallbackFocus]);
  const close = useCallback(() => setOpened(null), []);
  // The same element between renders, so the screen's stream does not render the form.
  const launcher = useMemo(
    () => (opened ? <SessionLauncher session={opened.session} returnFocus={returnFocus} onClose={close} /> : null),
    [opened, close],
  );
  return { open, launcher };
}

// A quiet icon button; the brass stays with the form's Launch.
export function NewSessionButton({ onNewSession }: { onNewSession: () => void }) {
  const small = usePointerUI();
  return (
    <IconButton
      label="New session"
      size={small ? "sm" : "md"}
      onClick={(event) => {
        // Safari does not focus a clicked button, and the form returns the focus to what held it.
        event.currentTarget.focus();
        onNewSession();
      }}
    >
      <Icon name="plus" size={small ? 18 : 20} />
    </IconButton>
  );
}
